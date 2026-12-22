import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fitness.errors import NotFoundError
from fitness.identity.models import User
from fitness.integrations.inference.provider import InferenceProvider
from fitness.proactive.checks import CHECKS, Context
from fitness.proactive.models import Notification, ProactiveSettings
from fitness.proactive.schemas import Settings
from fitness.profiles import service as profiles

log = logging.getLogger(__name__)
_LOCK = 7_310_001  # advisory lock: one run at a time across processes


# --- settings -------------------------------------------------------------------------


def get_settings(db: Session, user_id: uuid.UUID) -> Settings:
    row = db.get(ProactiveSettings, user_id)
    return Settings.model_validate(row.settings) if row else Settings()


def put_settings(db: Session, user_id: uuid.UUID, data: Settings) -> Settings:
    row = db.get(ProactiveSettings, user_id)
    stored = data.model_dump(mode="json")
    if row is None:
        db.add(ProactiveSettings(user_id=user_id, settings=stored))
    else:
        row.settings = stored
    db.flush()
    return data


# --- running --------------------------------------------------------------------------


def run_user(
    db: Session,
    user_id: uuid.UUID,
    inference: InferenceProvider | None = None,
    now: datetime | None = None,
) -> list[Notification]:
    """Run every enabled check for one user and store the notices that are new.
    Safe to call as often as you like: each occasion produces one notice."""
    settings = get_settings(db, user_id)
    if not settings.enabled:
        return []
    ctx = Context(
        db=db,
        user_id=user_id,
        now=now or datetime.now(UTC),
        tz=profiles.user_timezone(db, user_id),
        settings=settings,
        inference=inference,
    )
    created = []
    for kind, check in CHECKS.items():
        if kind in settings.disabled_kinds:
            continue
        try:
            with db.begin_nested():  # one failing check must not lose the others
                for notice in check(ctx):
                    new_id = db.scalar(
                        insert(Notification)
                        .values(
                            id=uuid.uuid7(),
                            user_id=user_id,
                            kind=notice.kind,
                            dedupe_key=notice.dedupe_key,
                            title=notice.title[:200],
                            body=notice.body[:4000],
                            data=notice.data,
                            created_at=ctx.now,
                        )  # fmt: skip
                        .on_conflict_do_nothing(index_elements=["user_id", "dedupe_key"])
                        .returning(Notification.id)
                    )
                    if new_id is not None:
                        created.append(db.get(Notification, new_id))
        except Exception:
            log.exception("proactive check %s failed", kind)
    return created


def run_all(
    db: Session,
    inference_for: Callable[[User], InferenceProvider | None] | None = None,
    now: datetime | None = None,
) -> int:
    """Every user. `inference_for(user)` gives the model to use for that person, or
    None to go without (each person's calls are theirs behind R2P). Returns the number
    of notices created; commits per user. Does nothing if another process is already
    running the checks."""
    if not db.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK}):
        return 0
    try:
        count = 0
        for user in list(db.scalars(select(User))):
            try:
                inference = inference_for(user) if inference_for else None
                count += len(run_user(db, user.id, inference, now))
                db.commit()
            except Exception:
                db.rollback()
                log.exception("proactive run failed for a user")
        return count
    finally:
        db.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _LOCK})
        db.commit()


# --- inbox ----------------------------------------------------------------------------


def list_notifications(
    db: Session, user_id: uuid.UUID, unread: bool = False, limit: int = 50
) -> list[Notification]:
    q = select(Notification).where(
        Notification.user_id == user_id, Notification.deleted_at.is_(None)
    )
    if unread:
        q = q.where(Notification.read_at.is_(None))
    return list(
        db.scalars(q.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit))
    )


def unread_count(db: Session, user_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None),
               Notification.deleted_at.is_(None))
    )  # fmt: skip


def _get(db: Session, user_id: uuid.UUID, notification_id: uuid.UUID) -> Notification:
    found = db.scalar(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
            Notification.deleted_at.is_(None),
        )
    )
    if found is None:
        raise NotFoundError("notification not found")
    return found


def mark_read(db: Session, user_id: uuid.UUID, notification_id: uuid.UUID) -> Notification:
    found = _get(db, user_id, notification_id)
    found.read_at = found.read_at or datetime.now(UTC)
    db.flush()
    return found


def mark_all_read(db: Session, user_id: uuid.UUID) -> int:
    result = db.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=datetime.now(UTC))
    )
    return result.rowcount


def delete(db: Session, user_id: uuid.UUID, notification_id: uuid.UUID) -> None:
    _get(db, user_id, notification_id).deleted_at = datetime.now(UTC)
    db.flush()
