"""The user's fitness schedule: plans with a time, checked against everything else
they have on. All conflict and free-time logic is arithmetic on intervals; no model
decides whether two things overlap."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import icalendar
from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.errors import ConflictError, DomainError, NotFoundError
from fitness.integrations.calendar.provider import CalendarProvider, ExternalEvent
from fitness.profiles.service import user_timezone
from fitness.scheduling.models import ScheduledEvent
from fitness.scheduling.schemas import (
    CalendarEntry,
    CalendarOut,
    Conflict,
    EventCreate,
    EventOut,
    EventUpdate,
    ExternalCalendarState,
    FreeSlot,
    FreeSlots,
)
from fitness.training.models import ProgramDay, WorkoutSession, WorkoutTemplate

MAX_RANGE_DAYS = 92
_SLOT_STEP_MIN = 15
_KIND_TITLES = {
    "workout": "Workout",
    "meal_prep": "Meal prep",
    "measurement": "Weigh-in",
    "recovery": "Recovery",
    "other": "Event",
}


@dataclass
class External:
    """The outcome of asking the external calendar, which is allowed to fail."""

    events: list[ExternalEvent]
    configured: bool
    error: str | None = None

    @property
    def checked(self) -> bool:
        return self.configured and self.error is None


def _external(calendar: CalendarProvider | None, start: datetime, end: datetime, tz) -> External:
    if calendar is None:
        return External([], configured=False)
    try:
        return External(calendar.events(start, end, tz), configured=True)
    except DomainError as e:
        # A broken feed must not take the schedule down with it; callers report it.
        return External([], configured=True, error=e.message)


def to_out(event: ScheduledEvent, now: datetime | None = None) -> EventOut:
    out = EventOut.model_validate(event)
    out.missed = event.status == "planned" and event.ends_at < (now or datetime.now(UTC))
    return out


# --- reading --------------------------------------------------------------------------


def get(db: Session, user_id: uuid.UUID, event_id: uuid.UUID, *, lock: bool = False):
    stmt = select(ScheduledEvent).where(
        ScheduledEvent.id == event_id, ScheduledEvent.user_id == user_id
    )
    if lock:
        stmt = stmt.with_for_update()
    event = db.scalar(stmt)
    if event is None:
        raise NotFoundError("scheduled event not found")
    return event


def _between(
    db: Session, user_id: uuid.UUID, start: datetime, end: datetime
) -> list[ScheduledEvent]:
    return list(
        db.scalars(
            select(ScheduledEvent)
            .where(
                ScheduledEvent.user_id == user_id,
                ScheduledEvent.starts_at < end,
                ScheduledEvent.ends_at > start,
            )
            .order_by(ScheduledEvent.starts_at)
        )
    )


def _day_bounds(db: Session, user_id: uuid.UUID, start: date, end: date):
    if end < start:
        raise DomainError("end must not be before start")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise DomainError(f"range may span at most {MAX_RANGE_DAYS} days")
    tz = user_timezone(db, user_id)
    first = datetime.combine(start, time.min, tzinfo=tz)
    last = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)
    return tz, first, last


def list_events(
    db: Session, user_id: uuid.UUID, start: date, end: date, status: str | None = None
) -> list[ScheduledEvent]:
    _, first, last = _day_bounds(db, user_id, start, end)
    events = _between(db, user_id, first, last)
    return [e for e in events if status is None or e.status == status]


# --- conflicts ------------------------------------------------------------------------


def conflicts(
    db: Session,
    user_id: uuid.UUID,
    calendar: CalendarProvider | None,
    starts_at: datetime,
    ends_at: datetime,
    *,
    ignore: uuid.UUID | None = None,
) -> tuple[list[Conflict], External]:
    """What a plan at this time would overlap: other planned events here, and blocking
    events on the user's other calendar."""
    found = [
        Conflict(source="schedule", title=e.title, starts_at=e.starts_at, ends_at=e.ends_at)
        for e in _between(db, user_id, starts_at, ends_at)
        if e.status == "planned" and e.id != ignore
    ]
    external = _external(calendar, starts_at, ends_at, user_timezone(db, user_id))
    found += [
        Conflict(source="calendar", title=e.title, starts_at=e.starts_at, ends_at=e.ends_at)
        for e in external.events
        if e.blocking and e.starts_at < ends_at and e.ends_at > starts_at
    ]
    return found, external


def _refuse(found: list[Conflict], tz) -> None:
    def describe(c: Conflict) -> str:
        begins, ends = c.starts_at.astimezone(tz), c.ends_at.astimezone(tz)
        where = "your calendar" if c.source == "calendar" else "your schedule"
        return f"'{c.title}' {begins:%a %d %b %H:%M}–{ends:%H:%M} ({where})"

    raise ConflictError("that time overlaps " + "; ".join(describe(c) for c in found))


# --- changing -------------------------------------------------------------------------


def create_event(
    db: Session,
    user_id: uuid.UUID,
    data: EventCreate,
    calendar: CalendarProvider | None = None,
    *,
    allow_conflicts: bool = False,
    created_by: str = "user",
) -> ScheduledEvent:
    tz = user_timezone(db, user_id)
    starts_at = data.starts_at
    ends_at = starts_at + timedelta(minutes=data.duration_min)
    if ends_at < datetime.now(UTC):
        raise DomainError("that time has passed; log what happened instead of scheduling it")
    if (data.template_id or data.program_day_id) and data.kind != "workout":
        raise DomainError("only a workout can be linked to a template or program day")

    title, template_id = data.title, data.template_id
    if data.program_day_id is not None:
        day = db.scalar(
            select(ProgramDay).where(
                ProgramDay.id == data.program_day_id, ProgramDay.user_id == user_id
            )
        )
        if day is None:
            raise NotFoundError("program day not found")
        if day.is_rest:
            raise DomainError("a rest day is not a workout to schedule")
        if template_id is not None and template_id != day.template_id:
            raise DomainError("that program day uses a different template; give only one")
        template_id = day.template_id
        title = title or (day.template.name if day.template else day.label)
    elif template_id is not None:
        template = db.scalar(
            select(WorkoutTemplate).where(
                WorkoutTemplate.id == template_id, WorkoutTemplate.user_id == user_id
            )
        )
        if template is None:
            raise NotFoundError("workout template not found")
        title = title or template.name

    if not allow_conflicts:
        found, _ = conflicts(db, user_id, calendar, starts_at, ends_at)
        if found:
            _refuse(found, tz)
    event = ScheduledEvent(
        user_id=user_id,
        kind=data.kind,
        title=title or _KIND_TITLES[data.kind],
        starts_at=starts_at,
        ends_at=ends_at,
        local_date=starts_at.astimezone(tz).date(),
        status="planned",
        notes=data.notes,
        created_by=created_by,
        template_id=template_id,
        program_day_id=data.program_day_id,
    )
    db.add(event)
    db.flush()
    return event


def update_event(
    db: Session,
    user_id: uuid.UUID,
    event_id: uuid.UUID,
    data: EventUpdate,
    calendar: CalendarProvider | None = None,
    *,
    allow_conflicts: bool = False,
) -> ScheduledEvent:
    event = get(db, user_id, event_id, lock=True)
    sent = data.model_fields_set
    tz = user_timezone(db, user_id)
    if "title" in sent and data.title is not None:
        event.title = data.title
    if "notes" in sent:
        event.notes = data.notes
    if "status" in sent and data.status is not None:
        if event.session_id is not None and data.status != "completed":
            raise ConflictError("this event has a logged workout; delete that session first")
        event.status = data.status

    moving = ("starts_at" in sent and data.starts_at is not None) or (
        "duration_min" in sent and data.duration_min is not None
    )
    if moving:
        if event.status != "planned":
            raise ConflictError(f"a {event.status} event cannot be moved")
        starts_at = data.starts_at or event.starts_at
        minutes = data.duration_min or round((event.ends_at - event.starts_at).total_seconds() / 60)
        ends_at = starts_at + timedelta(minutes=minutes)
        if ends_at < datetime.now(UTC):
            raise DomainError("that time has passed")
        if not allow_conflicts:
            found, _ = conflicts(db, user_id, calendar, starts_at, ends_at, ignore=event.id)
            if found:
                _refuse(found, tz)
        event.starts_at, event.ends_at = starts_at, ends_at
        event.local_date = starts_at.astimezone(tz).date()
    db.flush()
    return event


def delete_event(db: Session, user_id: uuid.UUID, event_id: uuid.UUID) -> None:
    db.delete(get(db, user_id, event_id))
    db.flush()


# --- the link between a plan and what happened ----------------------------------------


def complete_for_session(db: Session, user_id: uuid.UUID, session: WorkoutSession) -> None:
    """A workout was logged: mark the plan it fulfils, if there is exactly one answer.

    Candidates are workouts planned for the session's calendar day. The one for the
    same program day wins, then the same template, then the only one that day. With
    several equally good candidates nothing is linked; the user can do it by hand.
    """
    planned = list(
        db.scalars(
            select(ScheduledEvent)
            .where(
                ScheduledEvent.user_id == user_id,
                ScheduledEvent.kind == "workout",
                ScheduledEvent.status == "planned",
                ScheduledEvent.local_date == session.local_date,
            )
            .order_by(ScheduledEvent.starts_at)
        )
    )
    for matches in (
        [
            e
            for e in planned
            if session.program_day_id and e.program_day_id == session.program_day_id
        ],
        [e for e in planned if session.template_id and e.template_id == session.template_id],
        planned,
    ):
        if len(matches) == 1:
            matches[0].status, matches[0].session_id = "completed", session.id
            db.flush()
            return
        if matches:
            return  # ambiguous


def reopen_for_session(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> None:
    """The logged workout is being deleted: its plan is a plan again."""
    for event in db.scalars(
        select(ScheduledEvent).where(
            ScheduledEvent.user_id == user_id, ScheduledEvent.session_id == session_id
        )
    ):
        event.status, event.session_id = "planned", None
    db.flush()


# --- free time ------------------------------------------------------------------------


def free_slots(
    db: Session,
    user_id: uuid.UUID,
    calendar: CalendarProvider | None,
    start: date,
    end: date,
    *,
    duration_min: int = 60,
    earliest: time = time(6, 0),
    latest: time = time(22, 0),
    limit: int = 50,
) -> FreeSlots:
    """Gaps of at least `duration_min` between `earliest` and `latest` on each day,
    in the user's timezone, from now on."""
    if latest <= earliest:
        raise DomainError("latest must be after earliest")
    tz, first, last = _day_bounds(db, user_id, start, end)
    external = _external(calendar, first, last, tz)
    busy = sorted(
        [
            (e.starts_at, e.ends_at)
            for e in _between(db, user_id, first, last)
            if e.status == "planned"
        ]
        + [(e.starts_at, e.ends_at) for e in external.events if e.blocking]
    )
    now = datetime.now(tz)
    step = timedelta(minutes=_SLOT_STEP_MIN)
    soonest = (
        datetime.min.replace(tzinfo=tz)
        + ((now - datetime.min.replace(tzinfo=tz)) // step + 1) * step
    )
    need = timedelta(minutes=duration_min)

    slots: list[FreeSlot] = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        cursor = max(datetime.combine(day, earliest, tzinfo=tz), soonest)
        close = datetime.combine(day, latest, tzinfo=tz)
        for begins, ends in [*busy, (close, close)]:
            if begins >= close:
                begins = close
            if ends <= cursor:
                continue
            if begins - cursor >= need:
                slots.append(
                    FreeSlot(
                        date=day,
                        starts_at=cursor,
                        ends_at=begins,
                        minutes=round((begins - cursor).total_seconds() / 60),
                    )
                )
            cursor = max(cursor, ends)
            if cursor >= close:
                break
    return FreeSlots(
        slots=slots[:limit],
        external_calendar_checked=external.checked or not external.configured,
        external_calendar_error=external.error,
    )


# --- one calendar ---------------------------------------------------------------------


def calendar_view(
    db: Session, user_id: uuid.UUID, calendar: CalendarProvider | None, start: date, end: date
) -> CalendarOut:
    """Plans, what was actually done, and the user's other commitments, in time order."""
    tz, first, last = _day_bounds(db, user_id, start, end)
    now = datetime.now(UTC)
    entries = []
    linked = set()
    for event in _between(db, user_id, first, last):
        if event.status == "cancelled":
            continue
        linked.add(event.session_id)
        entries.append(
            CalendarEntry(
                type="scheduled",
                title=event.title,
                starts_at=event.starts_at,
                ends_at=event.ends_at,
                blocking=event.status == "planned",
                status=event.status,
                missed=to_out(event, now).missed,
                event_id=event.id,
                session_id=event.session_id,
            )
        )
    sessions = db.scalars(
        select(WorkoutSession).where(
            WorkoutSession.user_id == user_id,
            WorkoutSession.local_date >= start,
            WorkoutSession.local_date <= end,
        )
    )
    for session in sessions:
        if session.id in linked:
            continue  # already shown as its completed plan
        entries.append(
            CalendarEntry(
                type="workout",
                title=session.name or "Workout",
                starts_at=session.started_at,
                ends_at=session.ended_at,
                blocking=False,
                status="completed",
                session_id=session.id,
            )
        )
    external = _external(calendar, first, last, tz)
    for item in external.events:
        entries.append(
            CalendarEntry(
                type="external",
                title=item.title,
                starts_at=item.starts_at,
                ends_at=item.ends_at,
                all_day=item.all_day,
                blocking=item.blocking,
            )
        )
    entries.sort(key=lambda e: e.starts_at)
    return CalendarOut(
        start=start,
        end=end,
        entries=entries,
        external_calendar=ExternalCalendarState(
            configured=external.configured, available=external.checked, error=external.error
        ),
    )


def ics_feed(db: Session, user_id: uuid.UUID) -> bytes:
    """The schedule as an iCalendar feed, for subscribing from a phone or desktop
    calendar: the last 30 days and everything ahead."""
    since = datetime.now(UTC) - timedelta(days=30)
    feed = icalendar.Calendar()
    feed.add("prodid", "-//fitness//schedule//EN")
    feed.add("version", "2.0")
    feed.add("x-wr-calname", "Fitness")
    events = db.scalars(
        select(ScheduledEvent)
        .where(
            ScheduledEvent.user_id == user_id,
            ScheduledEvent.ends_at >= since,
            ScheduledEvent.status.in_(("planned", "completed")),
        )
        .order_by(ScheduledEvent.starts_at)
    )
    for event in events:
        entry = icalendar.Event()
        entry.add("uid", f"{event.id}@fitness")
        entry.add("summary", ("✓ " if event.status == "completed" else "") + event.title)
        entry.add("dtstart", event.starts_at.astimezone(UTC))
        entry.add("dtend", event.ends_at.astimezone(UTC))
        entry.add("dtstamp", event.updated_at.astimezone(UTC))
        if event.notes:
            entry.add("description", event.notes)
        feed.add_component(entry)
    return feed.to_ical()
