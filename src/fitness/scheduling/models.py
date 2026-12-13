import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class ScheduledEvent(IdMixin, TimestampMixin, Base):
    """Something the user plans to do at a time: a workout, meal prep, a weigh-in.

    A plan, not a record. A scheduled workout is never evidence that training happened:
    it becomes `completed` only by being linked to a logged session (or by the user
    saying so), and a planned event whose time has passed is reported as missed.
    """

    __tablename__ = "scheduled_events"
    __table_args__ = (Index("ix_scheduled_events_user_starts", "user_id", "starts_at"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str]  # workout | meal_prep | measurement | recovery | other
    title: Mapped[str]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    local_date: Mapped[date]  # the user's calendar day of starts_at, when scheduled
    status: Mapped[str] = mapped_column(
        server_default="planned"
    )  # planned|completed|skipped|cancelled
    notes: Mapped[str | None]
    created_by: Mapped[str] = mapped_column(server_default="user")  # user | agent

    # What a workout event plans to do, and the session that did it.
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_templates.id", ondelete="SET NULL")
    )
    program_day_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("program_days.id", ondelete="SET NULL")
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_sessions.id", ondelete="SET NULL")
    )
