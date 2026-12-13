import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class UserProfile(TimestampMixin, Base):
    __tablename__ = "user_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    display_name: Mapped[str | None]
    # IANA zone. Decides which local calendar day a meal or workout belongs to.
    timezone: Mapped[str] = mapped_column(server_default="UTC")
    birth_date: Mapped[date | None]
    sex: Mapped[str | None]
    height_cm: Mapped[float | None]
    # Display preference only. Storage is always canonical (g, kg, cm, kcal).
    unit_system: Mapped[str] = mapped_column(server_default="metric")
    training_experience: Mapped[str | None]
    # The user's overrides of which agent write-tools need approval: {tool_name: policy}.
    agent_tool_policies: Mapped[dict] = mapped_column(JSONB, server_default="{}")


class UserPreference(IdMixin, TimestampMixin, Base):
    """A reviewable statement about the user (allergy, dislike, equipment, constraint).

    Carries its source and status so an agent's wrong inference can be seen and retired
    rather than silently becoming part of the profile.
    """

    __tablename__ = "user_preferences"
    __table_args__ = (Index("ix_user_preferences_user_kind", "user_id", "kind"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str]
    value: Mapped[str]
    source: Mapped[str] = mapped_column(server_default="user_statement")
    status: Mapped[str] = mapped_column(server_default="active")
    last_confirmed_at: Mapped[datetime | None]
