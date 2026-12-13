import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

GoalCategory = Literal[
    "body_composition",
    "strength",
    "endurance",
    "consistency",
    "nutrition",
    "recovery",
    "athletic_performance",
    "general_wellness",
]
GoalStatus = Literal["active", "paused", "achieved", "abandoned"]


class GoalCreate(BaseModel):
    category: GoalCategory
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    metric_kind: str | None = Field(
        default=None,
        description="An observation metric that measures this goal, e.g. body_weight (kg), "
        "body_fat (percent), waist (cm), resting_heart_rate (bpm).",
    )
    baseline_value: float | None = Field(
        default=None,
        description="Starting value in the metric's unit. Omit to use the latest observation.",
    )
    target_value: float | None = Field(
        default=None,
        description="Target in the metric's canonical unit (kilograms for body_weight, "
        "never pounds).",
    )
    target_date: date | None = None
    priority: int = Field(default=3, ge=1, le=5, description="1 is highest.")


class GoalUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    baseline_value: float | None = None
    target_value: float | None = None
    target_date: date | None = None
    priority: int | None = Field(default=None, ge=1, le=5)
    status: GoalStatus | None = None


class GoalProgress(BaseModel):
    """Derived, never stored. Null fields mean "not enough data", not zero."""

    unit: str | None
    current_value: float | None
    current_observed_at: datetime | None
    fraction_complete: float | None


class GoalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category: str
    title: str
    description: str | None
    metric_kind: str | None
    baseline_value: float | None
    target_value: float | None
    target_date: date | None
    priority: int
    status: str
    created_at: datetime
    updated_at: datetime
    progress: GoalProgress | None = None
