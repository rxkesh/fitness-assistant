import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin
from fitness.nutrition.models import NutrientColumns


class Recipe(IdMixin, TimestampMixin, Base):
    """A dish: ingredients by weight, and how to make it. Its nutrition is never
    stored; it is computed from the ingredients every time it is read."""

    __tablename__ = "recipes"
    __table_args__ = (Index("ix_recipes_user_name", "user_id", "name"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    description: Mapped[str | None]
    servings: Mapped[float]  # how many portions the listed quantities make
    instructions: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    tags: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    prep_min: Mapped[int | None]
    cook_min: Mapped[int | None]
    source: Mapped[str] = mapped_column(server_default="user")  # user | ai_generated
    archived_at: Mapped[datetime | None]  # removed from use, kept because a plan refers to it

    ingredients: Mapped[list[RecipeIngredient]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="RecipeIngredient.position"
    )


class RecipeIngredient(IdMixin, NutrientColumns, Base):
    """Either a catalog food and a weight (nutrients come from the catalog), or a name,
    a weight and directly given nutrients for that weight."""

    __tablename__ = "recipe_ingredients"

    recipe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recipes.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    position: Mapped[int]
    food_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("foods.id", ondelete="SET NULL"))
    name: Mapped[str]
    quantity_g: Mapped[float]
    note: Mapped[str | None]  # "diced", "to taste"
    # True when the directly given nutrients are a model's estimate, not the user's.
    estimated: Mapped[bool] = mapped_column(server_default="false")


class MealPlan(IdMixin, TimestampMixin, Base):
    """Which recipes the user intends to eat on which days. A plan, not a record:
    nothing in it counts as eaten until an entry is logged as a meal.

        draft ──activate──▶ active ──▶ archived
    """

    __tablename__ = "meal_plans"
    __table_args__ = (Index("ix_meal_plans_user_dates", "user_id", "start_date"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    start_date: Mapped[date]
    end_date: Mapped[date]
    status: Mapped[str] = mapped_column(server_default="draft")
    notes: Mapped[str | None]
    source: Mapped[str] = mapped_column(server_default="user")  # user | ai_generated
    model: Mapped[str | None]
    # What generation could not honour, told to the user: [{code, message}].
    generation_notes: Mapped[list[dict]] = mapped_column(JSONB, server_default="[]")

    entries: Mapped[list[MealPlanEntry]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="MealPlanEntry.position"
    )


class MealPlanEntry(IdMixin, Base):
    __tablename__ = "meal_plan_entries"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("meal_plans.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    date: Mapped[date]
    slot: Mapped[str]  # breakfast | lunch | dinner | snack
    position: Mapped[int]
    recipe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recipes.id", ondelete="RESTRICT"))
    servings: Mapped[float]
    # Set when this entry was logged as eaten. The meal is the record; this is the link.
    meal_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("meals.id", ondelete="SET NULL"))

    recipe: Mapped[Recipe] = relationship(lazy="joined")


class ShoppingList(IdMixin, TimestampMixin, Base):
    __tablename__ = "shopping_lists"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("meal_plans.id", ondelete="SET NULL")
    )
    name: Mapped[str]

    items: Mapped[list[ShoppingListItem]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="ShoppingListItem.position"
    )


class ShoppingListItem(IdMixin, Base):
    __tablename__ = "shopping_list_items"

    list_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shopping_lists.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    position: Mapped[int]
    name: Mapped[str]
    food_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("foods.id", ondelete="SET NULL"))
    quantity_g: Mapped[float | None]  # null for items the user added by hand
    used_in: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")  # recipe names
    checked: Mapped[bool] = mapped_column(server_default="false")
