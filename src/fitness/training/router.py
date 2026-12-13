import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from fitness.errors import DomainError
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.profiles.service import today
from fitness.training import analytics, service
from fitness.training.schemas import (
    ExerciseCreate,
    ExerciseOut,
    ExerciseProgress,
    ExerciseUpdate,
    Modality,
    NextWorkout,
    ProgramCreate,
    ProgramOut,
    ProgramUpdate,
    SessionCreate,
    SessionIn,
    SessionOut,
    TemplateIn,
    TemplateOut,
    TrainingSummary,
)

router = APIRouter(prefix="/v1/training", tags=["training"])

MAX_RANGE_DAYS = 366
User = Depends(get_current_user_id)
Db = Depends(get_session)

# --- exercises ------------------------------------------------------------------------


@router.get("/exercises", response_model=list[ExerciseOut])
def list_exercises(
    q: str | None = None,
    modality: Modality | None = None,
    include_archived: bool = False,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    return service.list_exercises(
        db, user_id, q=q, modality=modality, include_archived=include_archived
    )


@router.post("/exercises", response_model=ExerciseOut, status_code=201)
def create_exercise(data: ExerciseCreate, user_id: uuid.UUID = User, db: Session = Db):
    exercise = service.create_exercise(db, user_id, data)
    db.commit()
    return exercise


@router.post("/exercises/import-defaults")
def import_default_exercises(user_id: uuid.UUID = User, db: Session = Db) -> dict:
    """Copy the starter library into the catalog. Safe to repeat."""
    added = service.import_default_exercises(db, user_id)
    db.commit()
    return {"added": added}


@router.patch("/exercises/{exercise_id}", response_model=ExerciseOut)
def update_exercise(
    exercise_id: uuid.UUID, data: ExerciseUpdate, user_id: uuid.UUID = User, db: Session = Db
):
    exercise = service.update_exercise(db, user_id, exercise_id, data)
    db.commit()
    return exercise


@router.delete("/exercises/{exercise_id}")
def delete_exercise(exercise_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db) -> dict:
    """Deletes an unused exercise. One with logged sets or template use is archived
    instead, so history keeps its meaning."""
    outcome = service.delete_exercise(db, user_id, exercise_id)
    db.commit()
    return {"outcome": outcome}


@router.get("/exercises/{exercise_id}/progress", response_model=ExerciseProgress)
def exercise_progress(exercise_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Per-session history and all-time records for one exercise."""
    return analytics.exercise_progress(db, service.get_exercise(db, user_id, exercise_id))


# --- templates ------------------------------------------------------------------------


@router.get("/templates", response_model=list[TemplateOut])
def list_templates(user_id: uuid.UUID = User, db: Session = Db):
    return [service.template_out(t) for t in service.list_templates(db, user_id)]


@router.post("/templates", response_model=TemplateOut, status_code=201)
def create_template(data: TemplateIn, user_id: uuid.UUID = User, db: Session = Db):
    template = service.create_template(db, user_id, data)
    db.commit()
    return service.template_out(template)


@router.get("/templates/{template_id}", response_model=TemplateOut)
def get_template(template_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.template_out(service.get_template(db, user_id, template_id))


@router.put("/templates/{template_id}", response_model=TemplateOut)
def replace_template(
    template_id: uuid.UUID, data: TemplateIn, user_id: uuid.UUID = User, db: Session = Db
):
    template = service.replace_template(db, user_id, template_id, data)
    db.commit()
    return service.template_out(template)


@router.delete("/templates/{template_id}", status_code=204)
def delete_template(template_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_template(db, user_id, template_id)
    db.commit()


# --- programs -------------------------------------------------------------------------


@router.get("/programs", response_model=list[ProgramOut])
def list_programs(user_id: uuid.UUID = User, db: Session = Db):
    return [service.program_out(db, p) for p in service.list_programs(db, user_id)]


@router.post("/programs", response_model=ProgramOut, status_code=201)
def create_program(data: ProgramCreate, user_id: uuid.UUID = User, db: Session = Db):
    program = service.create_program(db, user_id, data)
    db.commit()
    return service.program_out(db, program)


@router.get("/programs/{program_id}", response_model=ProgramOut)
def get_program(program_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.program_out(db, service.get_program(db, user_id, program_id))


@router.patch("/programs/{program_id}", response_model=ProgramOut)
def update_program(
    program_id: uuid.UUID, data: ProgramUpdate, user_id: uuid.UUID = User, db: Session = Db
):
    """Changing `days` creates a new program version and restarts the sequence."""
    program = service.update_program(db, user_id, program_id, data)
    db.commit()
    return service.program_out(db, program)


@router.post("/programs/{program_id}/activate", response_model=ProgramOut)
def activate_program(program_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    program = service.activate_program(db, user_id, program_id)
    db.commit()
    return service.program_out(db, program)


@router.post("/programs/{program_id}/deactivate", response_model=ProgramOut)
def deactivate_program(program_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    program = service.deactivate_program(db, user_id, program_id)
    db.commit()
    return service.program_out(db, program)


@router.delete("/programs/{program_id}", status_code=204)
def delete_program(program_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_program(db, user_id, program_id)
    db.commit()


@router.get("/programs/{program_id}/next", response_model=NextWorkout | None)
def next_workout(program_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """The next workout in the sequence, based on what was actually completed."""
    return service.next_workout(db, service.get_program(db, user_id, program_id))


# --- sessions -------------------------------------------------------------------------


@router.post("/sessions", response_model=SessionOut, status_code=201)
def log_session(
    data: SessionCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, max_length=200),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """Log a workout. Retrying with the same Idempotency-Key returns the original (200)."""
    session, created = service.log_session(db, user_id, data, idempotency_key)
    db.commit()
    if not created:
        response.status_code = 200
    return analytics.session_out(session, db)


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(
    start: date | None = None, end: date | None = None, user_id: uuid.UUID = User, db: Session = Db
):
    """Sessions by local calendar day; defaults to the last 30 days."""
    end = end or today(db, user_id)
    start = start or end - timedelta(days=29)
    _range(start, end)
    return [analytics.session_out(s) for s in service.list_sessions(db, user_id, start, end)]


@router.get("/sessions/{session_id}", response_model=SessionOut)
def get_session_(session_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return analytics.session_out(service.get_session(db, user_id, session_id), db)


@router.put("/sessions/{session_id}", response_model=SessionOut)
def replace_session(
    session_id: uuid.UUID, data: SessionIn, user_id: uuid.UUID = User, db: Session = Db
):
    """Replace a session's details and sets. Its plan link is fixed at creation."""
    session = service.replace_session(db, user_id, session_id, data)
    db.commit()
    return analytics.session_out(session, db)


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_session(db, user_id, session_id)
    db.commit()


# --- analytics ------------------------------------------------------------------------


@router.get("/summary", response_model=TrainingSummary)
def summary(
    window_days: int = Query(default=7, ge=1, le=MAX_RANGE_DAYS),
    end: date | None = None,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """Frequency, volume and plan adherence over a window ending on `end` (default today)."""
    end = end or today(db, user_id)
    return analytics.summary(db, user_id, end - timedelta(days=window_days - 1), end)


def _range(start: date, end: date) -> None:
    if end < start:
        raise DomainError("end must not be before start")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise DomainError(f"range may span at most {MAX_RANGE_DAYS} days")
