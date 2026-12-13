from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

Day = date  # models below have a field named `date`


class CheckinIn(BaseModel):
    """Everything is optional: say what you know. Ratings are 1 to 5."""

    sleep_quality: int | None = Field(default=None, ge=1, le=5, description="1 terrible, 5 great")
    energy: int | None = Field(default=None, ge=1, le=5, description="1 drained, 5 full")
    soreness: int | None = Field(default=None, ge=1, le=5, description="1 none, 5 severe")
    stress: int | None = Field(default=None, ge=1, le=5, description="1 calm, 5 overwhelmed")
    note: str | None = Field(default=None, max_length=1000)
    # Measurements, stored as observations for that day.
    sleep_hours: float | None = Field(default=None, ge=0, le=24)
    resting_heart_rate: float | None = Field(default=None, ge=20, le=200)
    heart_rate_variability: float | None = Field(default=None, ge=1, le=400)


class CheckinOut(BaseModel):
    date: Day
    sleep_quality: int | None
    energy: int | None
    soreness: int | None
    stress: int | None
    note: str | None
    sleep_hours: float | None
    resting_heart_rate: float | None
    heart_rate_variability: float | None
    updated_at: datetime | None


class Signal(BaseModel):
    code: str
    severity: Literal["notable", "strong"]
    message: str


class Measured(BaseModel):
    """A value for the day and the user's own recent normal. Null means unknown."""

    value: float | None
    baseline: float | None  # mean of the previous 28 days; null with fewer than 5 readings
    baseline_readings: int


class LoadNow(BaseModel):
    working_sets_last_7_days: int
    weekly_average_prior_4_weeks: float | None  # null until there are 3 weeks of history
    ratio: float | None  # last 7 days against that average
    consecutive_training_days: int  # ending yesterday
    days_since_last_session: int | None


class Readiness(BaseModel):
    """A rule-based reading of the user's own data. Not a medical assessment."""

    date: Day
    # unknown: fewer than two kinds of input for this day.
    status: Literal["ready", "caution", "rest_suggested", "unknown"]
    summary: str
    signals: list[Signal]
    sleep_hours: Measured
    resting_heart_rate: Measured
    heart_rate_variability: Measured
    checkin: CheckinOut | None
    load: LoadNow
    missing: list[str]  # inputs that would sharpen this and are not on record


class LoadWeek(BaseModel):
    start: date
    end: date
    sessions: int
    working_sets: int
    volume_kg: float
    mean_session_rpe: float | None


class MuscleLoad(BaseModel):
    muscle_group: str
    working_sets_last_7_days: int
    weekly_average_prior_4_weeks: float
    days_since_trained: int | None


class TrainingLoad(BaseModel):
    weeks: list[LoadWeek]  # oldest first; the last one ends on `end`
    now: LoadNow
    muscle_groups: list[MuscleLoad]
    signals: list[Signal]
