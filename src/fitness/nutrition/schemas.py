import uuid
from datetime import date, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Amount = Field(default=None, ge=0, le=100_000)

MealType = Literal["breakfast", "lunch", "dinner", "snack", "other"]
IdentificationMethod = Literal[
    "manual", "text_extraction", "image_estimation", "barcode", "label_scan", "saved_meal"
]
NutritionSource = Literal["user_entered", "nutrition_label", "food_database", "ai_estimated"]
PortionConfidence = Literal["exact", "high", "medium", "low"]
Completeness = Literal["complete", "partial"]


class Nutrients(BaseModel):
    """Null means unknown."""

    kcal: float | None = Amount
    protein_g: float | None = Amount
    carbs_g: float | None = Amount
    fat_g: float | None = Amount
    fiber_g: float | None = Amount


class Serving(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    grams: float = Field(gt=0, le=10_000)


# --- foods ---------------------------------------------------------------------------


class FoodCreate(Nutrients):
    """Nutrient values are per 100 g."""

    name: str = Field(min_length=1, max_length=200)
    brand: str | None = Field(default=None, max_length=200)
    kcal: float = Field(ge=0, le=902)  # pure fat is ~900 kcal / 100 g
    servings: list[Serving] = []


class FoodOut(Nutrients):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    brand: str | None
    source: str
    external_id: str | None
    servings: list[Serving]


class FoodCandidateOut(Nutrients):
    """A food from an external provider, not yet in the user's catalog."""

    provider: str
    external_id: str
    name: str
    brand: str | None
    servings: list[Serving]


class FoodImport(BaseModel):
    provider: str
    external_id: str


# --- meals ---------------------------------------------------------------------------


class MealItemIn(Nutrients):
    """Either a catalog food plus a quantity (nutrients are computed by the backend),
    or a free-form name with directly entered nutrient values."""

    food_id: uuid.UUID | None = None
    quantity_g: float | None = Field(default=None, gt=0, le=20_000)
    serving_label: str | None = None
    serving_count: float = Field(default=1, gt=0, le=100)

    name: str | None = Field(default=None, min_length=1, max_length=200)

    identification_method: IdentificationMethod = "manual"
    nutrition_source: NutritionSource | None = None  # direct entries only
    portion_confidence: PortionConfidence | None = None
    user_confirmed: bool = True

    @model_validator(mode="after")
    def _one_mode(self) -> Self:
        if self.food_id is not None:
            if (self.quantity_g is None) == (self.serving_label is None):
                raise ValueError("with food_id, give exactly one of quantity_g or serving_label")
            if any(getattr(self, n) is not None for n in Nutrients.model_fields):
                raise ValueError("nutrient values are computed for catalog foods; omit them")
        else:
            if self.name is None or self.kcal is None:
                raise ValueError(
                    'an item without food_id needs both "name" and "kcal" (a number: the '
                    'calories of the portion eaten), e.g. {"name": "pizza slice", "kcal": 285}'
                )
            if self.serving_label is not None:
                raise ValueError("serving_label requires food_id")
        return self


class MealIn(BaseModel):
    occurred_at: AwareDatetime | None = None  # defaults to now
    meal_type: MealType | None = None
    name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    items: list[MealItemIn] = Field(min_length=1, max_length=100)


class MealItemOut(Nutrients):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    food_id: uuid.UUID | None
    name: str
    quantity_g: float | None
    identification_method: str
    nutrition_source: str
    portion_confidence: str | None
    user_confirmed: bool


class Totals(Nutrients):
    # Nutrients for which at least one item has no value; their total is a lower bound.
    incomplete: list[str] = []


class MealOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    occurred_at: datetime
    local_date: date
    logged_at: datetime
    meal_type: str | None
    name: str | None
    notes: str | None
    items: list[MealItemOut]
    totals: Totals


# --- meal drafts (AI ingestion) --------------------------------------------------------

DraftStatus = Literal["pending", "ready", "failed", "confirmed", "discarded"]


class DraftItemEdit(Nutrients):
    """An item as the user wants it. Keep `id` to edit an extracted item (its numbers
    stay labelled as an estimate unless changed); omit it to add one. With `food_id`
    the nutrients come from the catalog, so give `quantity_g` and no nutrient values."""

    id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    food_id: uuid.UUID | None = None
    quantity_g: float | None = Field(default=None, gt=0, le=20_000)
    portion_confidence: PortionConfidence | None = None

    @model_validator(mode="after")
    def _one_mode(self) -> Self:
        if self.food_id is not None:
            if self.quantity_g is None:
                raise ValueError("with food_id, quantity_g is required")
            if any(getattr(self, n) is not None for n in Nutrients.model_fields):
                raise ValueError("nutrient values are computed for catalog foods; omit them")
        elif self.name is None or self.kcal is None:
            raise ValueError("without food_id, name and kcal are required")
        return self


class DraftUpdate(BaseModel):
    """Only the fields sent are changed. `items`, when sent, replaces the whole list."""

    occurred_at: AwareDatetime | None = None
    meal_type: MealType | None = None
    name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    items: list[DraftItemEdit] | None = Field(default=None, min_length=1, max_length=100)


class DraftEstimate(Nutrients):
    """What the model originally said, kept for comparison after edits."""

    quantity_g: float | None


class FoodMatch(BaseModel):
    food_id: uuid.UUID
    name: str
    brand: str | None
    kcal_per_100g: float | None


class DraftItemOut(Nutrients):
    """Nutrient values are for the portion, as they would be logged."""

    id: str
    name: str
    quantity_g: float | None
    food_id: uuid.UUID | None
    # ai_estimated: the model's numbers. nutrition_label: the model read them off a
    # label in a photo. user_entered: the user changed them.
    # food_database / user_entered with a food_id: computed from the catalog food.
    nutrition_source: NutritionSource
    portion_confidence: PortionConfidence | None
    assumptions: str | None
    estimate: DraftEstimate | None
    # Deterministic sanity checks on the model's numbers, e.g. "implausible_energy_density".
    flags: list[str]
    # Catalog foods this item could be logged as instead of the estimate.
    matches: list[FoodMatch]


class DraftImageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    content_type: str
    width: int
    height: int
    size_bytes: int


class MealDraftOut(BaseModel):
    id: uuid.UUID
    status: DraftStatus
    created_at: datetime
    input_text: str | None
    images: list[DraftImageOut]
    occurred_at: datetime
    meal_type: str | None
    name: str | None
    notes: str | None
    items: list[DraftItemOut]
    totals: Totals
    # Things the model was unsure about and would ask the user.
    questions: list[str]
    error: str | None
    model: str | None
    meal_id: uuid.UUID | None


# --- targets and days -----------------------------------------------------------------


class TargetIn(Nutrients):
    effective_from: date | None = None  # defaults to today in the user's timezone


class TargetOut(Nutrients):
    model_config = ConfigDict(from_attributes=True)

    effective_from: date


class DayMark(BaseModel):
    completeness: Completeness


class DayOut(BaseModel):
    date: date
    meal_count: int
    totals: Totals | None  # null when nothing is known about the day
    # complete | partial (user-stated), unmarked (meals logged), missing (no data: NOT zero)
    status: Literal["complete", "partial", "unmarked", "missing"]
    target: TargetOut | None


class DayMealOut(MealOut):
    # Paths of the photos this meal was read from, if it came from a photo draft.
    photos: list[str] = []


class DayDetail(DayOut):
    """One calendar day, looked back on: its status, totals, target and every meal."""

    meals: list[DayMealOut]


# --- analytics ------------------------------------------------------------------------


class Adherence(BaseModel):
    days_evaluated: int
    mean_fraction_of_target: float
    days_within_10_percent: int


class NutrientSummary(BaseModel):
    average: float | None  # per counted day; null when no day qualifies
    days_used: int
    adherence: Adherence | None


class Coverage(BaseModel):
    days_in_window: int
    days_with_meals: int
    days_marked_complete: int
    days_marked_partial: int
    days_missing: int
    days_counted: int  # days that feed the averages


class NutritionSummary(BaseModel):
    start: date
    end: date
    coverage: Coverage
    nutrients: dict[str, NutrientSummary]
    # Share of logged calories by where the numbers came from (measured vs estimated).
    kcal_share_by_source: dict[str, float]
