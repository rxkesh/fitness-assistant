from functools import lru_cache

from fitness.config import get_settings
from fitness.integrations.calendar.ics import IcsCalendarProvider
from fitness.integrations.calendar.provider import CalendarProvider


@lru_cache
def _ics(source: str, cache_seconds: float) -> IcsCalendarProvider:
    return IcsCalendarProvider(source, cache_seconds)  # one instance, so its cache is kept


def get_calendar_provider() -> CalendarProvider | None:
    """The configured external calendar, or None. FastAPI dependency; tests override it."""
    settings = get_settings()
    if not settings.calendar_ics_url:
        return None
    return _ics(settings.calendar_ics_url, settings.calendar_cache_seconds)
