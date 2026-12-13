"""An iCalendar (.ics) feed or file as a calendar. Google Calendar, Apple iCloud,
Outlook and Fastmail can all publish a private feed URL, so this covers most personal
calendars without any OAuth."""

import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import icalendar
import recurring_ical_events

from fitness.errors import ProviderUnavailableError
from fitness.integrations.calendar.provider import ExternalEvent

_MAX_BYTES = 10 * 1024 * 1024
_MAX_TITLE = 120


class IcsCalendarProvider:
    name = "ics"

    def __init__(self, source: str, cache_seconds: float = 300, client: httpx.Client | None = None):
        self._source = source.replace("webcal://", "https://", 1)
        self._cache_seconds = cache_seconds
        self._client = client or httpx.Client(timeout=10, follow_redirects=True)
        self._calendar: icalendar.Calendar | None = None
        self._loaded_at = 0.0

    def events(self, start: datetime, end: datetime, tz: ZoneInfo) -> list[ExternalEvent]:
        calendar = self._load()
        try:
            found = recurring_ical_events.of(calendar).between(start, end)
        except Exception as e:  # malformed recurrence rules surface here
            raise ProviderUnavailableError(f"calendar could not be read: {e}") from e
        events = []
        for item in found:
            if str(item.get("STATUS", "")).upper() == "CANCELLED":
                continue
            begins = item.get("DTSTART")
            if begins is None:
                continue
            ends = item.get("DTEND")
            all_day = not isinstance(begins.dt, datetime)
            starts_at = _aware(begins.dt, tz)
            if ends is not None:
                ends_at = _aware(ends.dt, tz)
            elif item.get("DURATION") is not None:
                ends_at = starts_at + item["DURATION"].dt
            else:
                ends_at = starts_at + (timedelta(days=1) if all_day else timedelta(0))
            if ends_at <= start or starts_at >= end:
                continue
            free = str(item.get("TRANSP", "OPAQUE")).upper() == "TRANSPARENT"
            events.append(
                ExternalEvent(
                    title=str(item.get("SUMMARY") or "Busy")[:_MAX_TITLE],
                    starts_at=starts_at,
                    ends_at=ends_at,
                    all_day=all_day,
                    blocking=not (all_day or free),
                )
            )
        return sorted(events, key=lambda e: e.starts_at)

    def _load(self) -> icalendar.Calendar:
        fresh = time.monotonic() - self._loaded_at < self._cache_seconds
        if self._calendar is not None and fresh:
            return self._calendar
        try:
            if self._source.startswith(("http://", "https://")):
                response = self._client.get(self._source)
                response.raise_for_status()
                raw = response.content
            else:
                raw = Path(self._source).expanduser().read_bytes()
            if len(raw) > _MAX_BYTES:
                raise ValueError("calendar is too large")
            self._calendar = icalendar.Calendar.from_ical(raw)
        except (httpx.HTTPError, OSError, ValueError) as e:
            # The address may hold a secret token: say what went wrong, never where.
            raise ProviderUnavailableError(
                f"the calendar feed could not be read ({type(e).__name__})"
            ) from e
        self._loaded_at = time.monotonic()
        return self._calendar


def _aware(value: date | datetime, tz: ZoneInfo) -> datetime:
    if not isinstance(value, datetime):
        return datetime(value.year, value.month, value.day, tzinfo=tz)
    return value if value.tzinfo is not None else value.replace(tzinfo=tz)
