import uuid
from datetime import date

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class RecoveryCheckin(IdMixin, TimestampMixin, Base):
    """How the user says they feel on one day: ratings from 1 to 5 and a note.

    Measured things (sleep duration, resting heart rate, HRV) are observations, not
    columns here. Null means the user did not say.
    """

    __tablename__ = "recovery_checkins"
    __table_args__ = (UniqueConstraint("user_id", "local_date"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    local_date: Mapped[date]
    sleep_quality: Mapped[int | None]  # 1 terrible .. 5 great
    energy: Mapped[int | None]  # 1 drained .. 5 full
    soreness: Mapped[int | None]  # 1 none .. 5 severe
    stress: Mapped[int | None]  # 1 calm .. 5 overwhelmed
    note: Mapped[str | None]
