import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, Index, LargeBinary, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin

# The tracked nutrient columns, shared by foods (per 100 g), meal items (absolute) and targets.
NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g", "fiber_g")


class NutrientColumns:
    # NULL always means "unknown", never zero.
    kcal: Mapped[float | None]
    protein_g: Mapped[float | None]
    carbs_g: Mapped[float | None]
    fat_g: Mapped[float | None]
    fiber_g: Mapped[float | None]


class Food(IdMixin, TimestampMixin, NutrientColumns, Base):
    """A food in the user's catalog. Nutrient columns are per 100 g."""

    __tablename__ = "foods"
    __table_args__ = (
        UniqueConstraint("user_id", "source", "external_id"),
        Index("ix_foods_user_name", "user_id", "name"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    brand: Mapped[str | None]
    source: Mapped[str] = mapped_column(server_default="user")  # user | usda_fdc | ...
    external_id: Mapped[str | None]
    servings: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")  # [{label, grams}]


class Meal(IdMixin, TimestampMixin, Base):
    __tablename__ = "meals"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key"),
        Index("ix_meals_user_local_date", "user_id", "local_date"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    occurred_at: Mapped[datetime]  # when it was eaten; created_at is when it was logged
    # The user's calendar day at the time of logging. Stored, not recomputed, so a later
    # timezone change (travel, moving) never reshuffles history.
    local_date: Mapped[date]
    meal_type: Mapped[str | None]
    name: Mapped[str | None]
    notes: Mapped[str | None]
    idempotency_key: Mapped[str | None]

    items: Mapped[list[MealItem]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="MealItem.id"
    )


class MealItem(IdMixin, NutrientColumns, Base):
    """One food in a meal. Nutrients are a snapshot taken at log time: editing or
    re-importing the catalog food later does not rewrite what was recorded."""

    __tablename__ = "meal_items"

    meal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("meals.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    food_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("foods.id", ondelete="SET NULL"))
    name: Mapped[str]
    quantity_g: Mapped[float | None]

    # Provenance: how the food was identified, where the numbers came from, how sure we are.
    identification_method: Mapped[str] = mapped_column(server_default="manual")
    nutrition_source: Mapped[str]
    portion_confidence: Mapped[str | None]
    user_confirmed: Mapped[bool] = mapped_column(server_default="true")


class NutritionTarget(IdMixin, TimestampMixin, NutrientColumns, Base):
    """Versioned daily targets. The target for a day is the row with the latest
    effective_from on or before it, so past adherence is judged by the target then in force."""

    __tablename__ = "nutrition_targets"
    __table_args__ = (UniqueConstraint("user_id", "effective_from"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    effective_from: Mapped[date]


class NutritionDay(TimestampMixin, Base):
    """The user's explicit statement about how completely a day was logged."""

    __tablename__ = "nutrition_days"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    local_date: Mapped[date] = mapped_column(primary_key=True)
    completeness: Mapped[str]  # complete | partial


class MealDraft(IdMixin, TimestampMixin, Base):
    """What a model read from a description or photos of a meal. A draft is not a meal:
    it counts toward nothing until the user confirms it, which creates the Meal.

        pending ──▶ ready ──confirm──▶ confirmed
            └────▶ failed ──(extract again)──▶ ready
        ready | failed ──discard──▶ discarded
    """

    __tablename__ = "meal_drafts"
    __table_args__ = (Index("ix_meal_drafts_user_status", "user_id", "status"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(server_default="pending")
    input_text: Mapped[str | None]
    occurred_at: Mapped[datetime]
    meal_type: Mapped[str | None]
    name: Mapped[str | None]
    notes: Mapped[str | None]
    # [{id, name, search_term, quantity_g, food_id, <nutrients>, portion_confidence,
    #   assumptions, estimate: {quantity_g, <nutrients>} | null}]
    items: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")
    questions: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    error: Mapped[str | None]
    model: Mapped[str | None]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    meal_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("meals.id", ondelete="SET NULL"))

    images: Mapped[list[MealDraftImage]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="MealDraftImage.id"
    )


class MealDraftImage(IdMixin, Base):
    """A meal photo, stored re-encoded (no EXIF, so no location) and downscaled."""

    __tablename__ = "meal_draft_images"

    draft_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("meal_drafts.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    content_type: Mapped[str]
    width: Mapped[int]
    height: Mapped[int]
    size_bytes: Mapped[int]
    data: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))
