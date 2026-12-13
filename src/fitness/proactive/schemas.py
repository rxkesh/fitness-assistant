import uuid
from datetime import datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal[
    "morning_briefing",
    "workout_reminder",
    "missed_workout",
    "weekly_review",
    "weigh_in_nudge",
    "logging_gap",
    "actions_expiring",
    "meal_plan_ending",
]
KINDS: tuple[str, ...] = Kind.__args__


class Settings(BaseModel):
    enabled: bool = True  # the master switch
    disabled_kinds: list[Kind] = Field(default=[], max_length=len(KINDS))
    morning_time: time = Field(default=time(7, 0), description="Local time of the briefing.")
    reminder_minutes: int = Field(default=60, ge=10, le=720, description="Before a workout.")
    weekly_review_weekday: int = Field(default=0, ge=0, le=6, description="0 is Monday.")
    # Have a model put the weekly review into words (the facts are stored either way).
    weekly_review_narrative: bool = True


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    title: str
    body: str
    data: dict
    created_at: datetime
    read_at: datetime | None


class RunResult(BaseModel):
    created: list[NotificationOut]
