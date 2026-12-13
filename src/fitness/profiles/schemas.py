import uuid
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

PreferenceKind = Literal[
    "allergy",
    "dietary_restriction",
    "food_preference",
    "food_dislike",
    # What they usually buy and where: "large Vital Farms eggs", "shops at Trader Joe's".
    # Used to make meal estimates fit the person.
    "food_context",
    "equipment",
    "schedule_constraint",
    "injury_or_limitation",
    "other",
]
PreferenceSource = Literal["user_statement", "inferred"]
PreferenceStatus = Literal["active", "retired"]


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    display_name: str | None
    timezone: str
    birth_date: date | None
    sex: str | None
    height_cm: float | None
    unit_system: str
    training_experience: str | None


class ProfileUpdate(BaseModel):
    display_name: str | None = None
    timezone: str | None = None
    birth_date: date | None = None
    sex: Literal["male", "female"] | None = None
    height_cm: float | None = Field(default=None, gt=50, lt=260)
    unit_system: Literal["metric", "imperial"] | None = None
    training_experience: Literal["beginner", "intermediate", "advanced"] | None = None

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                ZoneInfo(v)
            except (ZoneInfoNotFoundError, ValueError) as e:
                raise ValueError(f"unknown IANA timezone: {v}") from e
        return v


class PreferenceCreate(BaseModel):
    kind: PreferenceKind
    value: str = Field(min_length=1, max_length=500)
    source: PreferenceSource = "user_statement"


class PreferenceUpdate(BaseModel):
    value: str | None = Field(default=None, min_length=1, max_length=500)
    status: PreferenceStatus | None = None
    confirm: bool = False  # user re-affirmed it; also promotes an inferred preference


class PreferenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    value: str
    source: str
    status: str
    last_confirmed_at: datetime | None
    created_at: datetime
