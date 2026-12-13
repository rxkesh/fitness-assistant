import uuid
from datetime import date

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class Goal(IdMixin, TimestampMixin, Base):
    __tablename__ = "goals"
    __table_args__ = (Index("ix_goals_user_status", "user_id", "status"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    category: Mapped[str]
    title: Mapped[str]
    description: Mapped[str | None]
    # When set, progress is derived from observations of this metric; nothing is duplicated.
    metric_kind: Mapped[str | None]
    baseline_value: Mapped[float | None]
    target_value: Mapped[float | None]
    target_date: Mapped[date | None]
    priority: Mapped[int] = mapped_column(server_default="3")  # 1 = highest
    status: Mapped[str] = mapped_column(server_default="active")
