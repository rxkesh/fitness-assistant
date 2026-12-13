import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Finding(BaseModel):
    area: Literal["nutrition", "training", "body_weight", "recovery", "goals", "data"]
    # good: worth keeping up. info: context. attention: worth changing or watching.
    severity: Literal["good", "info", "attention"]
    code: str
    message: str


class WeekOut(BaseModel):
    """One Monday-to-Sunday week, computed from records. Null means not enough data."""

    week_start: date
    week_end: date
    complete: bool  # false while the week is still running
    days_elapsed: int
    facts: dict
    findings: list[Finding]


class ReviewIn(BaseModel):
    week_of: date | None = None  # any day of the week; default: the last finished week


class ReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    week_start: date
    week_end: date
    complete: bool
    facts: dict
    findings: list[Finding]
    narrative: str | None
    unverified_numbers: list[str]
    model: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime
