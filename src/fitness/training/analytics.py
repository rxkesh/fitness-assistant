"""Deterministic training analytics: planned-vs-actual, records, progress, summaries.

Only working sets count; warm-ups are stored but never feed volume, records or adherence.
"""

import uuid
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.training import service
from fitness.training.models import Exercise, ExerciseSet, WorkoutSession
from fitness.training.schemas import (
    ExerciseAdherence,
    ExerciseOut,
    ExerciseProgress,
    ExerciseSessionStats,
    PersonalRecord,
    PlanAdherence,
    PlannedExercise,
    Record,
    SessionOut,
    SetOut,
    TrainingSummary,
)

MAX_REPS_FOR_1RM = 12  # rep-max formulas drift badly beyond this


def estimated_1rm(weight_kg: float | None, reps: int | None) -> float | None:
    """Epley estimate. An estimate, not a tested max."""
    if not weight_kg or not reps or reps > MAX_REPS_FOR_1RM:
        return None
    return weight_kg if reps == 1 else round(weight_kg * (1 + reps / 30), 2)


def _working(sets: list[ExerciseSet]) -> list[ExerciseSet]:
    return [s for s in sets if s.set_type == "working"]


def adherence(sessions: list[WorkoutSession]) -> PlanAdherence | None:
    """Planned vs performed working sets, over the sessions that had a plan."""
    planned: dict[uuid.UUID, int] = defaultdict(int)
    completed: dict[uuid.UUID, int] = defaultdict(int)
    names: dict[uuid.UUID, str] = {}
    added: dict[str, None] = {}
    any_plan = False
    for session in sessions:
        if session.plan is None:
            continue
        any_plan = True
        done: dict[uuid.UUID, int] = defaultdict(int)
        for s in _working(session.sets):
            done[s.exercise_id] += 1
        plan_ids = set()
        for item in session.plan:
            ex_id = uuid.UUID(item["exercise_id"])
            plan_ids.add(ex_id)
            names[ex_id] = item["exercise_name"]
            planned[ex_id] += item["target_sets"]
            # Capped per session: extra sets on one day do not make up for a skipped one.
            completed[ex_id] += min(done[ex_id], item["target_sets"])
        for s in _working(session.sets):
            if s.exercise_id not in plan_ids:
                added[s.exercise.name] = None
    if not any_plan:
        return None
    total = sum(planned.values())
    return PlanAdherence(
        planned_sets=total,
        completed_sets=sum(completed.values()),
        fraction=round(sum(completed.values()) / total, 4) if total else 1.0,
        exercises=[
            ExerciseAdherence(
                exercise_id=i,
                exercise_name=names[i],
                planned_sets=planned[i],
                completed_sets=completed[i],
            )
            for i in planned
        ],
        added_exercises=list(added),
    )


def personal_records(db: Session, session: WorkoutSession) -> list[PersonalRecord]:
    """Records this session set against everything logged before it. A first-ever
    session for an exercise has nothing to beat, so it reports none."""
    current = [s for s in _working(session.sets) if s.weight_kg]
    if not current:
        return []
    prior = db.execute(
        select(ExerciseSet.exercise_id, ExerciseSet.weight_kg, ExerciseSet.reps)
        .join(WorkoutSession, ExerciseSet.session_id == WorkoutSession.id)
        .where(
            ExerciseSet.user_id == session.user_id,
            ExerciseSet.exercise_id.in_({s.exercise_id for s in current}),
            ExerciseSet.set_type == "working",
            ExerciseSet.weight_kg > 0,
            WorkoutSession.started_at < session.started_at,
        )
    ).all()

    def best(rows) -> dict[tuple[uuid.UUID, str], float]:
        out: dict[tuple[uuid.UUID, str], float] = {}
        for ex_id, weight, reps in rows:
            for kind, value in (
                ("max_weight", weight),
                ("estimated_1rm", estimated_1rm(weight, reps)),
            ):
                if value is not None and value > out.get((ex_id, kind), 0):
                    out[(ex_id, kind)] = value
        return out

    before = best(prior)
    now = best((s.exercise_id, s.weight_kg, s.reps) for s in current)
    names = {s.exercise_id: s.exercise.name for s in current}
    return [
        PersonalRecord(
            exercise_id=ex_id,
            exercise_name=names[ex_id],
            kind=kind,
            value=value,
            previous=before[(ex_id, kind)],
        )
        for (ex_id, kind), value in now.items()
        if (ex_id, kind) in before and value > before[(ex_id, kind)]
    ]


def session_out(session: WorkoutSession, db: Session | None = None) -> SessionOut:
    """Pass `db` to also compute personal records (single-session responses)."""
    return SessionOut(
        id=session.id,
        started_at=session.started_at,
        ended_at=session.ended_at,
        local_date=session.local_date,
        logged_at=session.created_at,
        name=session.name,
        notes=session.notes,
        session_rpe=session.session_rpe,
        template_id=session.template_id,
        program_day_id=session.program_day_id,
        sets=[
            SetOut(
                id=s.id,
                exercise_id=s.exercise_id,
                exercise_name=s.exercise.name,
                set_number=s.set_number,
                set_type=s.set_type,
                reps=s.reps,
                weight_kg=s.weight_kg,
                duration_s=s.duration_s,
                distance_m=s.distance_m,
                rpe=s.rpe,
            )
            for s in session.sets
        ],
        plan=[PlannedExercise(**p) for p in session.plan] if session.plan is not None else None,
        adherence=adherence([session]),
        personal_records=personal_records(db, session) if db is not None else None,
    )


def _sum(values) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known), 2) if known else None


def exercise_progress(db: Session, exercise: Exercise) -> ExerciseProgress:
    rows = db.execute(
        select(ExerciseSet, WorkoutSession.local_date)
        .join(WorkoutSession, ExerciseSet.session_id == WorkoutSession.id)
        .where(
            ExerciseSet.user_id == exercise.user_id,
            ExerciseSet.exercise_id == exercise.id,
            ExerciseSet.set_type == "working",
        )
        .order_by(WorkoutSession.started_at, ExerciseSet.position)
    ).all()

    by_session: dict[uuid.UUID, tuple[date, list[ExerciseSet]]] = {}
    for s, day in rows:
        by_session.setdefault(s.session_id, (day, []))[1].append(s)

    records: dict[str, Record] = {}

    def consider(name: str, value: float | None, day: date, session_id, lower_is_better=False):
        if value is None:
            return
        held = records.get(name)
        if held is None or (value < held.value if lower_is_better else value > held.value):
            records[name] = Record(value=round(value, 2), date=day, session_id=session_id)

    sessions = []
    for session_id, (day, sets) in by_session.items():
        stats = ExerciseSessionStats(
            session_id=session_id,
            date=day,
            working_sets=len(sets),
            total_reps=_sum(s.reps for s in sets),
            volume_kg=_sum(
                s.reps * s.weight_kg for s in sets if s.reps is not None and s.weight_kg is not None
            ),
            top_weight_kg=max((s.weight_kg for s in sets if s.weight_kg is not None), default=None),
            best_estimated_1rm_kg=max(
                (e for s in sets if (e := estimated_1rm(s.weight_kg, s.reps)) is not None),
                default=None,
            ),
            distance_m=_sum(s.distance_m for s in sets),
            duration_s=_sum(s.duration_s for s in sets),
        )
        sessions.append(stats)
        consider("max_weight_kg", stats.top_weight_kg or None, day, session_id)
        consider("estimated_1rm_kg", stats.best_estimated_1rm_kg, day, session_id)
        consider("max_session_volume_kg", stats.volume_kg or None, day, session_id)
        for s in sets:
            consider("max_reps", s.reps or None, day, session_id)
            consider("longest_distance_m", s.distance_m, day, session_id)
            consider("longest_duration_s", s.duration_s, day, session_id)
            if s.distance_m and s.duration_s and s.distance_m >= 400:
                pace = s.duration_s / s.distance_m * 1000
                consider("best_pace_s_per_km", pace, day, session_id, lower_is_better=True)

    return ExerciseProgress(
        exercise=ExerciseOut.model_validate(exercise), records=records, sessions=sessions
    )


def summary(db: Session, user_id: uuid.UUID, start: date, end: date) -> TrainingSummary:
    sessions = service.list_sessions(db, user_id, start, end)
    working = [s for session in sessions for s in _working(session.sets)]
    by_muscle: dict[str, int] = defaultdict(int)
    for s in working:
        for group in s.exercise.muscle_groups:
            by_muscle[group] += 1
    durations = [
        (s.ended_at - s.started_at).total_seconds() for s in sessions if s.ended_at is not None
    ]
    days = (end - start).days + 1
    return TrainingSummary(
        start=start,
        end=end,
        sessions=len(sessions),
        days_trained=len({s.local_date for s in sessions}),
        sessions_per_week=round(len(sessions) / days * 7, 2),
        working_sets=len(working),
        volume_kg=round(sum(s.reps * s.weight_kg for s in working if s.reps and s.weight_kg), 2),
        distance_m=round(sum(s.distance_m or 0 for s in working), 2),
        session_duration_s=sum(durations),
        sessions_with_duration=len(durations),
        working_sets_by_muscle_group=dict(sorted(by_muscle.items())),
        plan_adherence=adherence(sessions),
    )
