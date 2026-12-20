"""Move a person's data from one sign-in to another: `python -m fitness.identity move`.

For switching to R2P sign-in: everything recorded in dev mode belongs to the local
user, `dev:local-user`. Moving it to `r2p:<your R2P id>` makes it yours when you
sign in through R2P. Your R2P id is `principal.id` from R2P's `GET /auth/me`.

    python -m fitness.identity move dev:local-user r2p:<id> [--dry-run]

Every row points at the account's internal id, so the move only changes which
sign-in the account answers to; it can be undone by moving back. The target must
not have recorded anything yet. An account that only exists because the person
opened the app once (a default profile, notification settings) is removed first,
and the moved account's settings take its place: the command lists those settings,
in a dry run too, so nothing is replaced unannounced.
"""

import argparse
import sys
import uuid
from dataclasses import dataclass, field

from sqlalchemy import Table, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import fitness.models  # noqa: F401  (every table, so none is missed when counting)
from fitness.identity.models import User
from fitness.identity.provider import Identity
from fitness.infrastructure.database.base import Base
from fitness.infrastructure.database.session import get_sessionmaker

PROVIDERS = ("dev", "r2p", "test")
# One row per person, made when they first open the app, not anything they recorded.
SETTINGS_TABLES = frozenset({"user_profiles", "proactive_settings"})


class MoveError(Exception):
    pass


@dataclass
class MovePlan:
    moved: dict[str, int]
    """Rows that now answer to the target sign-in, per table."""
    replaced: dict[str, int] = field(default_factory=dict)
    """The target's own settings rows, removed so the moved account's take their place."""


def parse_identity(text: str) -> Identity:
    provider, sep, subject = text.partition(":")
    if not sep or provider not in PROVIDERS or not subject:
        raise MoveError(f"expected PROVIDER:SUBJECT with PROVIDER one of {PROVIDERS}: {text!r}")
    if provider == "r2p":
        try:
            subject = str(uuid.UUID(subject))
        except ValueError:
            raise MoveError(f"an R2P subject is the person's id, a UUID: {subject!r}") from None
    return Identity(provider=provider, subject=subject)


def _owned_tables() -> list[tuple[Table, str]]:
    """Every (table, column) that points at a user."""
    found = []
    for table in Base.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if fk.column.table.name == User.__tablename__:
                found.append((table, fk.parent.name))
    return found


def owned_rows(db: Session, user_id: uuid.UUID) -> dict[str, int]:
    """How many rows each table holds for this user, leaving out empty tables."""
    counts = {}
    for table, column in _owned_tables():
        n = db.scalar(select(func.count()).select_from(table).where(table.c[column] == user_id))
        if n:
            counts[table.name] = n
    return counts


def _find(db: Session, who: Identity) -> User | None:
    """The account, locked until the move commits or rolls back.

    Saving anything for an account first takes a share lock on its row (the foreign
    key), so while this lock is held nobody can add to either account. Without it, a
    record saved between the check that the target is empty and the delete of the
    target's account would be deleted with it.
    """
    return db.scalar(
        select(User)
        .where(User.identity_provider == who.provider, User.subject == who.subject)
        .with_for_update()
    )


def move(db: Session, source: Identity, target: Identity, *, dry_run: bool) -> MovePlan:
    """Point the source account at the target sign-in. Returns what moved and what the
    target loses, per table."""
    if source == target:
        raise MoveError("the source and the target are the same")
    user = _find(db, source)
    if user is None:
        raise MoveError(f"no account signs in as {source.provider}:{source.subject}")
    plan = MovePlan(moved=owned_rows(db, user.id))
    existing = _find(db, target)
    if existing is not None:
        rows = owned_rows(db, existing.id)
        plan.replaced = {t: n for t, n in rows.items() if t in SETTINGS_TABLES}
        theirs = {t: n for t, n in rows.items() if t not in SETTINGS_TABLES}
        if theirs:
            listed = ", ".join(f"{t} ({n})" for t, n in sorted(theirs.items()))
            raise MoveError(
                f"{target.provider}:{target.subject} already has data, so nothing was moved: "
                f"{listed}"
            )
    if dry_run:
        db.rollback()
        return plan
    if existing is not None:
        db.delete(existing)
        db.flush()
    user.identity_provider, user.subject = target.provider, target.subject
    try:
        db.commit()
    except IntegrityError:
        # The target signed in for the first time during the move.
        db.rollback()
        raise MoveError(
            f"{target.provider}:{target.subject} signed in during the move; nothing was "
            "moved. Run it again."
        ) from None
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    move_cmd = commands.add_parser("move", help="move an account to another sign-in")
    move_cmd.add_argument("source", help="e.g. dev:local-user")
    move_cmd.add_argument("target", help="e.g. r2p:<your R2P id>")
    move_cmd.add_argument("--dry-run", action="store_true", help="report, change nothing")
    args = parser.parse_args(argv)

    try:
        source, target = parse_identity(args.source), parse_identity(args.target)
        with get_sessionmaker()() as db:
            plan = move(db, source, target, dry_run=args.dry_run)
    except MoveError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    who = f"{target.provider}:{target.subject}"
    verb = "Would move" if args.dry_run else "Moved"
    print(f"{verb} {sum(plan.moved.values())} row(s) to {who}")
    for name, n in sorted(plan.moved.items()):
        print(f"  {name}: {n}")
    if plan.replaced:
        verb = "Would replace" if args.dry_run else "Replaced"
        print(f"{verb} {who}'s own settings with the moved account's:")
        for name, n in sorted(plan.replaced.items()):
            print(f"  {name}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
