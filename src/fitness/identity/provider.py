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
from fitness.errors import UnauthorizedError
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


R2P_USER_ID_HEADER = "x-r2p-user-id"


class R2PIdentityProvider:
    """Behind the R2P Gateway (docs/r2p-apps-proposal.md §3.2).

    The Gateway checks the person's session or app token, strips anything the client
    sent under these names, and sets X-R2P-User-Id to their R2P id, which never
    changes. This trusts the header only because the API then listens on a unix socket
    that only the R2P edge may open; the app refuses requests over TCP in this mode.
    """

    def resolve(self, request: Request) -> Identity:
        sent = request.headers.get(R2P_USER_ID_HEADER, "")
        try:
            subject = uuid.UUID(sent)
        except ValueError:
            raise UnauthorizedError("not signed in through R2P") from None
        return Identity(provider="r2p", subject=str(subject))


def get_identity_provider() -> IdentityProvider:
    mode = get_settings().auth_mode
    if mode == "dev":
        return DevIdentityProvider()
    if mode == "r2p":
        return R2PIdentityProvider()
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
