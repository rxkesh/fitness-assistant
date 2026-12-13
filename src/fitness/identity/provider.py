"""Authentication (who is this?) lives behind IdentityProvider.

Authorization (which rows may they touch?) is enforced by every domain service taking a
resolved ``user_id`` and filtering on it. Clients never supply user ids.
"""

import uuid
from dataclasses import dataclass
from typing import Protocol

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fitness.config import get_settings
from fitness.identity.models import User
from fitness.infrastructure.database.session import get_session


@dataclass(frozen=True)
class Identity:
    provider: str
    subject: str


class IdentityProvider(Protocol):
    def resolve(self, request: Request) -> Identity: ...


class DevIdentityProvider:
    """Standalone development: one seeded local user, no credentials."""

    def resolve(self, request: Request) -> Identity:
        return Identity(provider="dev", subject="local-user")


def get_identity_provider() -> IdentityProvider:
    mode = get_settings().auth_mode
    if mode == "dev":
        return DevIdentityProvider()
    raise RuntimeError(f"unsupported auth mode: {mode}")


def get_current_user_id(
    request: Request,
    provider: IdentityProvider = Depends(get_identity_provider),
    db: Session = Depends(get_session),
) -> uuid.UUID:
    identity = provider.resolve(request)
    where = (User.identity_provider == identity.provider, User.subject == identity.subject)
    user_id = db.scalar(select(User.id).where(*where))
    if user_id is None:
        # First sight of this subject: provision. ON CONFLICT handles concurrent first requests.
        db.execute(
            insert(User)
            .values(id=uuid.uuid7(), identity_provider=identity.provider, subject=identity.subject)
            .on_conflict_do_nothing()
        )
        db.commit()
        user_id = db.scalar(select(User.id).where(*where))
    return user_id
