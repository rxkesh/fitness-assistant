import uuid
from datetime import date, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from fitness.nutrition.schemas import MealType, Nutrients, TargetOut, Totals

Slot = Literal["breakfast", "lunch", "dinner", "snack"]
PlanStatus = Literal["draft", "active", "archived"]
Day = date  # models below have a field named `date`, which would shadow the type
MAX_PLAN_DAYS = 14


# --- recipes --------------------------------------------------------------------------


class IngredientIn(Nutrients):
    """A catalog food and a weight, or a name, a weight and the nutrients of that
    weight (kcal at least)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    food_id: uuid.UUID | None = None
    quantity_g: float = Field(gt=0, le=20_000)
    note: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _one_mode(self) -> Self:
        if self.food_id is not None:
            if any(getattr(self, n) is not None for n in Nutrients.model_fields):
                raise ValueError("nutrient values are computed for catalog foods; omit them")
        elif self.name is None or self.kcal is None:
            raise ValueError('an ingredient without food_id needs "name" and "kcal"')
        return self


class RecipeIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    servings: float = Field(default=1, gt=0, le=100)
    ingredients: list[IngredientIn] = Field(min_length=1, max_length=60)
    instructions: list[str] = Field(default=[], max_length=40)
    tags: list[str] = Field(default=[], max_length=12)
    prep_min: int | None = Field(default=None, ge=0, le=1440)
    cook_min: int | None = Field(default=None, ge=0, le=1440)


class IngredientOut(Nutrients):
    """Nutrient values are for this ingredient's whole quantity in the recipe."""

    name: str
    food_id: uuid.UUID | None
    quantity_g: float
    note: str | None
    # catalog: computed from a catalog food. entered: the user's numbers.
    # estimated: a model's numbers. unknown: a catalog food that no longer exists.
    nutrition_source: Literal["catalog", "entered", "estimated", "unknown"]


class Conflict(BaseModel):
    """An ingredient that goes against something the user has said about themselves."""

    kind: Literal["allergy", "dietary_restriction"]
    constraint: str  # the user's own words, e.g. "peanuts"
    ingredient: str


class RecipeOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    servings: float
    ingredients: list[IngredientOut]
    instructions: list[str]
    tags: list[str]
    prep_min: int | None
    cook_min: int | None
    source: str
    archived_at: datetime | None
    totals: Totals  # the whole recipe
    per_serving: Totals
    # Share of the recipe's calories that rests on a model's estimate (0 to 1).
    estimated_kcal_share: float
    conflicts: list[Conflict]


class RecipeLog(BaseModel):
    servings: float = Field(default=1, gt=0, le=20)
    occurred_at: AwareDatetime | None = None
    meal_type: MealType | None = None


# --- plans ----------------------------------------------------------------------------


class EntryIn(BaseModel):
    date: Day
    slot: Slot
    recipe_id: uuid.UUID
    servings: float = Field(default=1, gt=0, le=20)


class EntryUpdate(BaseModel):
    date: Day | None = None
    slot: Slot | None = None
    recipe_id: uuid.UUID | None = None
    servings: float | None = Field(default=None, gt=0, le=20)


class PlanIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    status: Literal["draft", "active"] = "active"
    entries: list[EntryIn] = Field(min_length=1, max_length=120)


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    status: PlanStatus | None = None


class Issue(BaseModel):
    # blocker: goes against an allergy or dietary restriction; the plan cannot be
    # activated without acknowledging it. warning: worth a look.
    severity: Literal["blocker", "warning"]
    code: str
    message: str
    date: Day | None = None
    recipe_id: uuid.UUID | None = None


class EntryOut(Nutrients):
    """Nutrient values are for the planned number of servings."""

    id: uuid.UUID
    date: Day
    slot: str
    recipe_id: uuid.UUID
    recipe_name: str
    servings: float
    meal_id: uuid.UUID | None  # set once this entry was logged as eaten


class PlanDay(BaseModel):
    date: Day
    entries: list[EntryOut]
    totals: Totals
    target: TargetOut | None
    kcal_fraction_of_target: float | None


class PlanOut(BaseModel):
    id: uuid.UUID
    name: str
    start_date: date
    end_date: date
    status: str
    notes: str | None
    source: str
    model: str | None
    created_at: datetime
    days: list[PlanDay]
    issues: list[Issue]
    generation_notes: list[dict]


class PlanSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    start_date: date
    end_date: date
    status: str
    source: str


class GenerateIn(BaseModel):
    start_date: date
    days: int = Field(default=7, ge=1, le=7)
    slots: list[Slot] = Field(default=["breakfast", "lunch", "dinner"], min_length=1, max_length=4)
    notes: str | None = Field(
        default=None, max_length=1000, description="Anything to steer it: time, cuisine, budget."
    )


# --- shopping -------------------------------------------------------------------------


class ShoppingItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    food_id: uuid.UUID | None
    quantity_g: float | None
    used_in: list[str]
    checked: bool


class ShoppingListOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    plan_id: uuid.UUID | None
    name: str
    created_at: datetime
    items: list[ShoppingItemOut]


class ShoppingItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    quantity_g: float | None = Field(default=None, gt=0, le=100_000)


class ShoppingItemUpdate(BaseModel):
    checked: bool
