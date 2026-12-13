import uuid
from datetime import date, time

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.integrations.calendar.provider import CalendarProvider
from fitness.integrations.calendar.registry import get_calendar_provider
from fitness.scheduling import service
from fitness.scheduling.schemas import (
    CalendarOut,
    EventCreate,
    EventOut,
    EventStatus,
    EventUpdate,
    FreeSlots,
)

router = APIRouter(prefix="/v1", tags=["schedule"])

User = Depends(get_current_user_id)
Db = Depends(get_session)
Calendar = Depends(get_calendar_provider)
AllowConflicts = Query(
    default=False, description="Schedule it even though it overlaps something else."
)


@router.get("/calendar", response_model=CalendarOut)
def calendar(
    start: date,
    end: date,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: CalendarProvider | None = Calendar,
):
    """One view of a date range: what is planned here, the workouts actually logged,
    and events from the user's other calendar when one is configured."""
    return service.calendar_view(db, user_id, provider, start, end)


@router.get("/calendar.ics")
def calendar_feed(user_id: uuid.UUID = User, db: Session = Db):
    """The schedule as an iCalendar feed to subscribe to from another calendar app."""
    return Response(content=service.ics_feed(db, user_id), media_type="text/calendar")


@router.get("/schedule/free-slots", response_model=FreeSlots)
def free_slots(
    start: date,
    end: date,
    duration_min: int = Query(default=60, ge=5, le=600),
    earliest: time = Query(default=time(6, 0), description="Local time of day."),
    latest: time = Query(default=time(22, 0), description="Local time of day."),
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: CalendarProvider | None = Calendar,
):
    """Times with nothing on, long enough for `duration_min`, computed from the
    schedule and the external calendar."""
    return service.free_slots(
        db, user_id, provider, start, end,
        duration_min=duration_min, earliest=earliest, latest=latest,
    )  # fmt: skip


@router.post("/schedule/events", response_model=EventOut, status_code=201)
def create_event(
    data: EventCreate,
    allow_conflicts: bool = AllowConflicts,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: CalendarProvider | None = Calendar,
):
    """Plan something. Refused with 409 if it overlaps another plan or a commitment on
    the external calendar, unless `allow_conflicts=true`."""
    event = service.create_event(db, user_id, data, provider, allow_conflicts=allow_conflicts)
    db.commit()
    return service.to_out(event)


@router.get("/schedule/events", response_model=list[EventOut])
def list_events(
    start: date,
    end: date,
    status: EventStatus | None = None,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    return [service.to_out(e) for e in service.list_events(db, user_id, start, end, status)]


@router.get("/schedule/events/{event_id}", response_model=EventOut)
def get_event(event_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.to_out(service.get(db, user_id, event_id))


@router.patch("/schedule/events/{event_id}", response_model=EventOut)
def update_event(
    event_id: uuid.UUID,
    data: EventUpdate,
    allow_conflicts: bool = AllowConflicts,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: CalendarProvider | None = Calendar,
):
    """Move it, rename it, or change its status (skipped, cancelled, completed)."""
    event = service.update_event(
        db, user_id, event_id, data, provider, allow_conflicts=allow_conflicts
    )
    db.commit()
    return service.to_out(event)


@router.delete("/schedule/events/{event_id}", status_code=204)
def delete_event(event_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_event(db, user_id, event_id)
    db.commit()
