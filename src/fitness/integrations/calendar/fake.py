from datetime import datetime
from zoneinfo import ZoneInfo

from fitness.integrations.calendar.provider import ExternalEvent


class FakeCalendarProvider:
    """A fixed list of events (or an exception to raise), for tests."""

    name = "fake"

    def __init__(self, events: list[ExternalEvent] | Exception):
        self._events = events

    def events(self, start: datetime, end: datetime, tz: ZoneInfo) -> list[ExternalEvent]:
        if isinstance(self._events, Exception):
            raise self._events
        return [e for e in self._events if e.ends_at > start and e.starts_at < end]
