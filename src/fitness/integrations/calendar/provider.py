"""Read access to the user's other commitments, wherever they live.

Scheduling only needs to know when the user is busy. A provider answers that for a
time range; whether it reads an ICS feed, a CalDAV server or R2P's calendar is an
adapter concern.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class ExternalEvent:
    title: str
    starts_at: datetime  # timezone-aware
    ends_at: datetime
    all_day: bool = False
    # False for all-day and "free" events: shown on the calendar, but they do not
    # prevent scheduling (a birthday is not a reason to skip a workout).
    blocking: bool = True


class CalendarProvider(Protocol):
    name: str

    def events(self, start: datetime, end: datetime, tz: ZoneInfo) -> list[ExternalEvent]:
        """Events overlapping [start, end). `tz` is the user's zone, for events stored
        without one. Raises ProviderUnavailableError when the calendar cannot be read."""
        ...
