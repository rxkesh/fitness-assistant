import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class Observation(IdMixin, TimestampMixin, Base):
    """One measured scalar fact about the user at a point in time.

    Observations are the source of truth; trends and interpretations are always derived.
    Body measurements, manual check-in numbers and (later) wearable samples all land here.
    """

    __tablename__ = "observations"
    __table_args__ = (
        # Re-importing the same wearable/provider sample must not duplicate it.
        UniqueConstraint("user_id", "source", "external_id"),
        Index("ix_observations_user_kind_time", "user_id", "kind", "observed_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str]
    value: Mapped[float]  # in the canonical unit for `kind` (see metrics.py)
    observed_at: Mapped[datetime]
    source: Mapped[str] = mapped_column(server_default="manual")
    external_id: Mapped[str | None]
