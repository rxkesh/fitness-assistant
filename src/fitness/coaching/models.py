import uuid
from datetime import date

from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class CoachingReview(IdMixin, TimestampMixin, Base):
    """A week as it stood when the review was written: the computed facts, the findings
    rules drew from them, and optionally a model's wording of both. A snapshot; the
    live numbers are always available from the week endpoint."""

    __tablename__ = "coaching_reviews"
    __table_args__ = (UniqueConstraint("user_id", "week_start"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    week_start: Mapped[date]
    week_end: Mapped[date]
    complete: Mapped[bool]  # false when written before the week ended
    facts: Mapped[dict] = mapped_column(JSONB)
    findings: Mapped[list[dict]] = mapped_column(JSONB)
    narrative: Mapped[str | None]  # the model's words; null when no model was available
    # Numbers in the narrative that appear nowhere in the facts.
    unverified_numbers: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    model: Mapped[str | None]
    error: Mapped[str | None]  # why there is no narrative, if one was attempted
