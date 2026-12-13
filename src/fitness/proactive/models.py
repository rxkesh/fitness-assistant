import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class Notification(IdMixin, Base):
    """Something the app noticed and wants the user to see. It is only ever a notice:
    creating one changes nothing else, and acting on it is the user's choice."""

    __tablename__ = "notifications"
    __table_args__ = (
        # One notice per occasion, however often the checks run.
        UniqueConstraint("user_id", "dedupe_key"),
        Index("ix_notifications_user_created", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str]
    dedupe_key: Mapped[str]
    title: Mapped[str]
    body: Mapped[str]
    # Ids of what it is about (event_id, review_id, plan_id, ...), for a client to link to.
    data: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime]
    read_at: Mapped[datetime | None]
    # Dismissed by the user. The row stays so the same occasion is not announced again.
    deleted_at: Mapped[datetime | None]


class ProactiveSettings(TimestampMixin, Base):
    """Per-user choices about proactive notices. No row means the defaults."""

    __tablename__ = "proactive_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    settings: Mapped[dict] = mapped_column(JSONB)
