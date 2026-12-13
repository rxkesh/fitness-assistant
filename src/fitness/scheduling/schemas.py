import uuid
from datetime import date, datetime, time
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

EventKind = Literal["workout", "meal_prep", "measurement", "recovery", "other"]
EventStatus = Literal["planned", "completed", "skipped", "cancelled"]


class EventCreate(BaseModel):
    kind: EventKind = "workout"
    title: str | None = Field(default=None, min_length=1, max_length=200)
    starts_at: AwareDatetime
    duration_min: int = Field(default=60, ge=5, le=600)
    notes: str | None = Field(default=None, max_length=2000)
    # For a workout: what it plans to do. At most one.
    template_id: uuid.UUID | None = None
    program_day_id: uuid.UUID | None = None


class EventUpdate(BaseModel):
    """Only the fields sent are changed."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    starts_at: AwareDatetime | None = None
    duration_min: int | None = Field(default=None, ge=5, le=600)
    status: EventStatus | None = None
    notes: str | None = Field(default=None, max_length=2000)


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    title: str
    starts_at: datetime
    ends_at: datetime
    local_date: date
    status: str
    # Still planned although its time has passed. Derived, never stored: nothing is
    # recorded about a workout that did not happen.
    missed: bool = False
    notes: str | None
    created_by: str
    template_id: uuid.UUID | None
    program_day_id: uuid.UUID | None
    session_id: uuid.UUID | None


class Conflict(BaseModel):
    source: Literal["schedule", "calendar"]
    title: str
    starts_at: datetime
    ends_at: datetime


class FreeSlot(BaseModel):
    """A stretch with nothing scheduled, at least as long as was asked for."""

    date: date
    starts_at: datetime
    ends_at: datetime
    minutes: int


class FreeSlots(BaseModel):
    slots: list[FreeSlot]
    # False when an external calendar is configured but could not be read: the slots
    # then only account for this app's own schedule.
    external_calendar_checked: bool
    external_calendar_error: str | None = None


class CalendarEntry(BaseModel):
    # scheduled: a plan in this app. workout: a session that was actually logged.
    # external: an event from the user's other calendar.
    type: Literal["scheduled", "workout", "external"]
    title: str
    starts_at: datetime
    ends_at: datetime | None
    all_day: bool = False
    blocking: bool = True
    status: str | None = None
    missed: bool = False
    event_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None


class ExternalCalendarState(BaseModel):
    configured: bool
    available: bool
    error: str | None = None


class CalendarOut(BaseModel):
    start: date
    end: date
    entries: list[CalendarEntry]
    external_calendar: ExternalCalendarState


class DayWindow(BaseModel):
    earliest: time = time(6, 0)
    latest: time = time(22, 0)
