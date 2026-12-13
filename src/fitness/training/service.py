import uuid
from datetime import UTC, date, datetime

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from fitness.errors import ConflictError, DomainError, NotFoundError
from fitness.profiles.service import user_timezone
from fitness.search import name_matches
from fitness.training.library import DEFAULT_EXERCISES
from fitness.training.models import (
    Exercise,
    ExerciseSet,
    ProgramDay,
    ProgramVersion,
    TemplateExercise,
    TrainingProgram,
    WorkoutSession,
    WorkoutTemplate,
)
from fitness.training.schemas import (
    ExerciseCreate,
    ExerciseUpdate,
    NextWorkout,
    ProgramCreate,
    ProgramDayIn,
    ProgramDayOut,
    ProgramOut,
    ProgramUpdate,
    SessionCreate,
    SessionIn,
    SetIn,
    Targets,
    TemplateExerciseOut,
    TemplateIn,
    TemplateOut,
)

TARGET_FIELDS = tuple(Targets.model_fields)

# --- exercises ------------------------------------------------------------------------


def create_exercise(db: Session, user_id: uuid.UUID, data: ExerciseCreate) -> Exercise:
    if db.scalar(
        select(Exercise.id).where(Exercise.user_id == user_id, Exercise.name == data.name)
    ):
        raise ConflictError(f"an exercise named '{data.name}' already exists")
    exercise = Exercise(user_id=user_id, **data.model_dump())
    db.add(exercise)
    db.flush()
    return exercise


def import_default_exercises(db: Session, user_id: uuid.UUID) -> int:
    """Adds the starter library, skipping names the user already has. Returns rows added."""
    result = db.execute(
        insert(Exercise)
        .values(
            [
                dict(
                    id=uuid.uuid7(),
                    user_id=user_id,
                    name=n,
                    modality=m,
                    muscle_groups=g,
                    equipment=e,
                )
                for n, m, g, e in DEFAULT_EXERCISES
            ]
        )
        .on_conflict_do_nothing(index_elements=["user_id", "name"])
        .returning(Exercise.id)
    )
    return len(result.all())


def get_exercise(db: Session, user_id: uuid.UUID, exercise_id: uuid.UUID) -> Exercise:
    exercise = db.scalar(
        select(Exercise).where(Exercise.id == exercise_id, Exercise.user_id == user_id)
    )
    if exercise is None:
        raise NotFoundError("exercise not found")
    return exercise


def list_exercises(
    db: Session,
    user_id: uuid.UUID,
    *,
    q: str | None = None,
    modality: str | None = None,
    include_archived: bool = False,
) -> list[Exercise]:
    stmt = select(Exercise).where(Exercise.user_id == user_id)
    stmt = stmt.where(name_matches(Exercise.name, q))
    if modality:
        stmt = stmt.where(Exercise.modality == modality)
    if not include_archived:
        stmt = stmt.where(Exercise.archived_at.is_(None))
    return list(db.scalars(stmt.order_by(Exercise.name)))


def update_exercise(
    db: Session, user_id: uuid.UUID, exercise_id: uuid.UUID, data: ExerciseUpdate
) -> Exercise:
    exercise = get_exercise(db, user_id, exercise_id)
    fields = data.model_dump(exclude_unset=True)
    if fields.get("name") and fields["name"] != exercise.name:
        clash = select(Exercise.id).where(
            Exercise.user_id == user_id, Exercise.name == fields["name"]
        )
        if db.scalar(clash):
            raise ConflictError(f"an exercise named '{fields['name']}' already exists")
        exercise.name = fields["name"]
    if fields.get("muscle_groups") is not None:
        exercise.muscle_groups = fields["muscle_groups"]
    if "equipment" in fields:
        exercise.equipment = fields["equipment"]
    if fields.get("archived") is not None:
        exercise.archived_at = datetime.now(UTC) if fields["archived"] else None
    db.flush()
    return exercise


def delete_exercise(db: Session, user_id: uuid.UUID, exercise_id: uuid.UUID) -> str:
    """Deletes an unused exercise; archives one that history or a template refers to."""
    exercise = get_exercise(db, user_id, exercise_id)
    referenced = db.scalar(
        select(
            exists().where(ExerciseSet.exercise_id == exercise.id)
            | exists().where(TemplateExercise.exercise_id == exercise.id)
        )
    )
    if referenced:
        exercise.archived_at = exercise.archived_at or datetime.now(UTC)
        db.flush()
        return "archived"
    db.delete(exercise)
    db.flush()
    return "deleted"


def _owned_exercises(db: Session, user_id: uuid.UUID, ids: set[uuid.UUID]) -> dict:
    found = {
        e.id: e
        for e in db.scalars(
            select(Exercise).where(Exercise.user_id == user_id, Exercise.id.in_(ids))
        )
    }
    if missing := ids - found.keys():
        raise NotFoundError(f"exercise not found: {sorted(map(str, missing))[0]}")
    return found


# --- templates ------------------------------------------------------------------------


def _apply_template(db: Session, user_id: uuid.UUID, template: WorkoutTemplate, data: TemplateIn):
    _owned_exercises(db, user_id, {e.exercise_id for e in data.exercises})
    template.name = data.name
    template.notes = data.notes
    template.exercises = [
        TemplateExercise(user_id=user_id, position=i, **e.model_dump())
        for i, e in enumerate(data.exercises)
    ]


def create_template(db: Session, user_id: uuid.UUID, data: TemplateIn) -> WorkoutTemplate:
    template = WorkoutTemplate(user_id=user_id)
    _apply_template(db, user_id, template, data)
    db.add(template)
    db.flush()
    return template


def get_template(db: Session, user_id: uuid.UUID, template_id: uuid.UUID) -> WorkoutTemplate:
    template = db.scalar(
        select(WorkoutTemplate).where(
            WorkoutTemplate.id == template_id, WorkoutTemplate.user_id == user_id
        )
    )
    if template is None:
        raise NotFoundError("workout template not found")
    return template


def list_templates(db: Session, user_id: uuid.UUID) -> list[WorkoutTemplate]:
    return list(
        db.scalars(
            select(WorkoutTemplate)
            .where(WorkoutTemplate.user_id == user_id)
            .order_by(WorkoutTemplate.name)
        )
    )


def replace_template(
    db: Session, user_id: uuid.UUID, template_id: uuid.UUID, data: TemplateIn
) -> WorkoutTemplate:
    template = get_template(db, user_id, template_id)
    _apply_template(db, user_id, template, data)
    db.flush()
    db.refresh(template)
    return template


def delete_template(db: Session, user_id: uuid.UUID, template_id: uuid.UUID) -> None:
    db.delete(get_template(db, user_id, template_id))
    db.flush()


def template_out(template: WorkoutTemplate) -> TemplateOut:
    return TemplateOut(
        id=template.id,
        name=template.name,
        notes=template.notes,
        exercises=[
            TemplateExerciseOut(
                exercise_id=e.exercise_id,
                exercise_name=e.exercise.name,
                notes=e.notes,
                **{f: getattr(e, f) for f in TARGET_FIELDS},
            )
            for e in template.exercises
        ],
    )


def _plan_snapshot(template: WorkoutTemplate) -> list[dict]:
    return [
        {
            "exercise_id": str(e.exercise_id),
            "exercise_name": e.exercise.name,
            **{f: getattr(e, f) for f in TARGET_FIELDS},
        }
        for e in template.exercises
    ]


# --- programs -------------------------------------------------------------------------


def _add_version(
    db: Session, user_id: uuid.UUID, program: TrainingProgram, days: list[ProgramDayIn]
) -> None:
    for template_id in {d.template_id for d in days if d.template_id}:
        get_template(db, user_id, template_id)
    if all(d.template_id is None for d in days):
        raise DomainError("a program needs at least one workout day")
    db.add(
        ProgramVersion(
            program_id=program.id,
            user_id=user_id,
            version=program.current_version,
            days=[
                ProgramDay(
                    user_id=user_id,
                    position=i,
                    label=d.label,
                    is_rest=d.template_id is None,
                    template_id=d.template_id,
                )
                for i, d in enumerate(days)
            ],
        )
    )


def create_program(db: Session, user_id: uuid.UUID, data: ProgramCreate) -> TrainingProgram:
    program = TrainingProgram(
        id=uuid.uuid7(),
        user_id=user_id,
        name=data.name,
        description=data.description,
        current_version=1,
        status="inactive",
    )
    db.add(program)
    _add_version(db, user_id, program, data.days)
    db.flush()
    if data.activate:
        activate_program(db, user_id, program.id)
    return program


def get_program(db: Session, user_id: uuid.UUID, program_id: uuid.UUID) -> TrainingProgram:
    program = db.scalar(
        select(TrainingProgram).where(
            TrainingProgram.id == program_id, TrainingProgram.user_id == user_id
        )
    )
    if program is None:
        raise NotFoundError("training program not found")
    return program


def list_programs(db: Session, user_id: uuid.UUID) -> list[TrainingProgram]:
    return list(
        db.scalars(
            select(TrainingProgram)
            .where(TrainingProgram.user_id == user_id)
            .order_by(TrainingProgram.created_at)
        )
    )


def active_program(db: Session, user_id: uuid.UUID) -> TrainingProgram | None:
    return db.scalar(
        select(TrainingProgram).where(
            TrainingProgram.user_id == user_id, TrainingProgram.status == "active"
        )
    )


def update_program(
    db: Session, user_id: uuid.UUID, program_id: uuid.UUID, data: ProgramUpdate
) -> TrainingProgram:
    program = get_program(db, user_id, program_id)
    if data.name is not None:
        program.name = data.name
    if "description" in data.model_fields_set:
        program.description = data.description
    if data.days is not None:
        program.current_version += 1
        _add_version(db, user_id, program, data.days)
    db.flush()
    return program


def activate_program(db: Session, user_id: uuid.UUID, program_id: uuid.UUID) -> TrainingProgram:
    """Makes this the user's one active program."""
    program = get_program(db, user_id, program_id)
    for other in list_programs(db, user_id):
        other.status = "active" if other.id == program.id else "inactive"
    db.flush()
    return program


def deactivate_program(db: Session, user_id: uuid.UUID, program_id: uuid.UUID) -> TrainingProgram:
    program = get_program(db, user_id, program_id)
    program.status = "inactive"
    db.flush()
    return program


def delete_program(db: Session, user_id: uuid.UUID, program_id: uuid.UUID) -> None:
    db.delete(get_program(db, user_id, program_id))
    db.flush()


def current_days(db: Session, program: TrainingProgram) -> list[ProgramDay]:
    version = db.scalar(
        select(ProgramVersion).where(
            ProgramVersion.program_id == program.id,
            ProgramVersion.version == program.current_version,
        )
    )
    return version.days


def _day_out(day: ProgramDay) -> ProgramDayOut:
    return ProgramDayOut(
        id=day.id,
        position=day.position,
        label=day.label,
        is_rest=day.is_rest,
        template_id=day.template_id,
        template_name=day.template.name if day.template else None,
    )


def program_out(db: Session, program: TrainingProgram) -> ProgramOut:
    return ProgramOut(
        id=program.id,
        name=program.name,
        description=program.description,
        status=program.status,
        version=program.current_version,
        days=[_day_out(d) for d in current_days(db, program)],
    )


def next_workout(db: Session, program: TrainingProgram) -> NextWorkout | None:
    """The next workout in the program's sequence, by what was actually done.

    Position comes from the most recent session logged against the current version, not
    from the calendar: a missed day does not skip a workout, it just happens later.
    """
    days = current_days(db, program)
    last = db.execute(
        select(ProgramDay.position, WorkoutSession.local_date)
        .join(WorkoutSession, WorkoutSession.program_day_id == ProgramDay.id)
        .where(ProgramDay.id.in_([d.id for d in days]))
        .order_by(WorkoutSession.started_at.desc())
        .limit(1)
    ).first()
    start = (last.position + 1) if last else 0
    for offset in range(len(days)):
        day = days[(start + offset) % len(days)]
        if not day.is_rest:
            return NextWorkout(
                program_id=program.id,
                program_name=program.name,
                day=_day_out(day),
                rest_days_before=offset,
                last_session_date=last.local_date if last else None,
            )
    return None


# --- sessions -------------------------------------------------------------------------


def _check_set(exercise: Exercise, s: SetIn) -> None:
    m = exercise.modality
    if m == "strength" and (s.reps is None or s.weight_kg is None):
        raise DomainError(f"'{exercise.name}' sets need reps and weight_kg")
    if m == "bodyweight" and s.reps is None:
        raise DomainError(f"'{exercise.name}' sets need reps (weight_kg is added load)")
    if m == "cardio" and s.duration_s is None and s.distance_m is None:
        raise DomainError(f"'{exercise.name}' needs duration_s or distance_m")
    if m in ("mobility", "sport") and s.duration_s is None:
        raise DomainError(f"'{exercise.name}' needs duration_s")


def _apply_session(db: Session, user_id: uuid.UUID, session: WorkoutSession, data: SessionIn):
    exercises = _owned_exercises(db, user_id, {s.exercise_id for s in data.sets})
    session.started_at = data.started_at or session.started_at or datetime.now(UTC)
    session.ended_at = data.ended_at
    if session.ended_at and session.ended_at < session.started_at:
        raise DomainError("ended_at must not be before started_at")
    session.local_date = session.started_at.astimezone(user_timezone(db, user_id)).date()
    session.name = data.name
    session.notes = data.notes
    session.session_rpe = data.session_rpe
    counts: dict[uuid.UUID, int] = {}
    sets = []
    for position, s in enumerate(data.sets):
        _check_set(exercises[s.exercise_id], s)
        counts[s.exercise_id] = counts.get(s.exercise_id, 0) + 1
        sets.append(
            ExerciseSet(
                user_id=user_id,
                position=position,
                set_number=counts[s.exercise_id],
                **s.model_dump(),
            )
        )
    session.sets = sets


def log_session(
    db: Session, user_id: uuid.UUID, data: SessionCreate, idempotency_key: str | None = None
) -> tuple[WorkoutSession, bool]:
    """Returns (session, created). A repeated idempotency key returns the original."""

    def existing() -> WorkoutSession | None:
        return db.scalar(
            select(WorkoutSession).where(
                WorkoutSession.user_id == user_id,
                WorkoutSession.idempotency_key == idempotency_key,
            )
        )

    if idempotency_key is not None and (session := existing()) is not None:
        return session, False

    session = WorkoutSession(user_id=user_id, idempotency_key=idempotency_key)
    template = None
    if data.program_day_id is not None:
        day = db.scalar(
            select(ProgramDay).where(
                ProgramDay.id == data.program_day_id, ProgramDay.user_id == user_id
            )
        )
        if day is None:
            raise NotFoundError("program day not found")
        if day.is_rest:
            raise DomainError("cannot log a workout against a rest day")
        session.program_day_id = day.id
        template = day.template
    elif data.template_id is not None:
        template = get_template(db, user_id, data.template_id)
    if template is not None:
        session.template_id = template.id
        session.plan = _plan_snapshot(template)
        data.name = data.name or template.name

    _apply_session(db, user_id, session, data)
    db.add(session)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()  # a concurrent request with the same key won the race
        if idempotency_key is None or (session := existing()) is None:
            raise
        return session, False
    # Imported here: scheduling depends on training, not the other way round.
    from fitness.scheduling.service import complete_for_session

    complete_for_session(db, user_id, session)
    return session, True


def get_session(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> WorkoutSession:
    session = db.scalar(
        select(WorkoutSession).where(
            WorkoutSession.id == session_id, WorkoutSession.user_id == user_id
        )
    )
    if session is None:
        raise NotFoundError("workout session not found")
    return session


def replace_session(
    db: Session, user_id: uuid.UUID, session_id: uuid.UUID, data: SessionIn
) -> WorkoutSession:
    session = get_session(db, user_id, session_id)
    _apply_session(db, user_id, session, data)
    db.flush()
    db.refresh(session)
    return session


def delete_session(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> None:
    from fitness.scheduling.service import reopen_for_session

    session = get_session(db, user_id, session_id)
    reopen_for_session(db, user_id, session.id)
    db.delete(session)
    db.flush()


def list_sessions(db: Session, user_id: uuid.UUID, start: date, end: date) -> list[WorkoutSession]:
    return list(
        db.scalars(
            select(WorkoutSession)
            .where(
                WorkoutSession.user_id == user_id,
                WorkoutSession.local_date >= start,
                WorkoutSession.local_date <= end,
            )
            .order_by(WorkoutSession.started_at)
        )
    )
