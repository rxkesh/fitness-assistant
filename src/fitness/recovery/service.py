"""Recovery: what the user reports about how they feel, and what their own data says.

Readiness is arithmetic over the user's records compared with their own recent normal.
Every signal names the numbers behind it, missing inputs are listed rather than
assumed, and nothing here diagnoses anything.
"""

import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from statistics import mean

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.nutrition import analytics as nutrition_analytics
from fitness.observations import service as observations
from fitness.observations.models import Observation
from fitness.observations.schemas import ObservationCreate
from fitness.profiles import service as profiles
from fitness.recovery.models import RecoveryCheckin
from fitness.recovery.schemas import (
    CheckinIn,
    CheckinOut,
    LoadNow,
    LoadWeek,
    Measured,
    MuscleLoad,
    Readiness,
    Signal,
    TrainingLoad,
)
from fitness.training import service as training
from fitness.training.models import WorkoutSession

BASELINE_DAYS = 28
MIN_BASELINE_READINGS = 5
_RATINGS = ("sleep_quality", "energy", "soreness", "stress")
# Check-in field -> (observation kind, factor to the stored unit).
_MEASURED = {
    "sleep_hours": ("sleep_duration", 60.0),
    "resting_heart_rate": ("resting_heart_rate", 1.0),
    "heart_rate_variability": ("heart_rate_variability", 1.0),
}


# --- check-ins ------------------------------------------------------------------------


def _by_day(
    db: Session, user_id: uuid.UUID, kind: str, start: date, end: date
) -> dict[date, float]:
    """The latest reading of each local day in [start, end]."""
    tz = profiles.user_timezone(db, user_id)
    rows = db.scalars(
        select(Observation)
        .where(
            Observation.user_id == user_id,
            Observation.kind == kind,
            Observation.observed_at >= datetime.combine(start, time.min, tz),
            Observation.observed_at < datetime.combine(end + timedelta(days=1), time.min, tz),
        )
        .order_by(Observation.observed_at)
    )
    return {o.observed_at.astimezone(tz).date(): o.value for o in rows}


def _stored(db: Session, user_id: uuid.UUID, day: date) -> RecoveryCheckin | None:
    return db.scalar(
        select(RecoveryCheckin).where(
            RecoveryCheckin.user_id == user_id, RecoveryCheckin.local_date == day
        )
    )


def checkin_out(db: Session, user_id: uuid.UUID, day: date) -> CheckinOut | None:
    row = _stored(db, user_id, day)
    measured = {}
    for field, (kind, factor) in _MEASURED.items():
        value = _by_day(db, user_id, kind, day, day).get(day)
        measured[field] = None if value is None else round(value / factor, 2)
    if row is None and all(v is None for v in measured.values()):
        return None
    return CheckinOut(
        date=day,
        **{r: getattr(row, r) if row else None for r in (*_RATINGS, "note")},
        **measured,
        updated_at=row.updated_at if row else None,
    )


def save_checkin(db: Session, user_id: uuid.UUID, day: date, data: CheckinIn) -> None:
    """Record or amend the day's check-in. Only the fields sent are changed."""
    sent = data.model_fields_set
    row = _stored(db, user_id, day)
    if row is None and sent & {*_RATINGS, "note"}:
        row = RecoveryCheckin(user_id=user_id, local_date=day)
        db.add(row)
    for field in (*_RATINGS, "note"):
        if field in sent:
            setattr(row, field, getattr(data, field))
    tz = profiles.user_timezone(db, user_id)
    for field, (kind, factor) in _MEASURED.items():
        if field not in sent:
            continue
        key = f"checkin:{day}:{kind}"
        previous = db.scalar(
            select(Observation).where(
                Observation.user_id == user_id, Observation.external_id == key
            )
        )
        if previous is not None:
            db.delete(previous)
            db.flush()
        value = getattr(data, field)
        if value is not None:
            observations.record(
                db,
                user_id,
                ObservationCreate(
                    kind=kind,
                    value=value * factor,
                    # Morning of that day: sleep and resting heart rate are waking measures.
                    observed_at=datetime.combine(day, time(7, 0), tz),
                    external_id=key,
                ),
            )
    db.flush()


def delete_checkin(db: Session, user_id: uuid.UUID, day: date) -> None:
    """Removes the ratings and note, and the measurements entered with the check-in."""
    row = _stored(db, user_id, day)
    if row is not None:
        db.delete(row)
    for kind, _ in _MEASURED.values():
        previous = db.scalar(
            select(Observation).where(
                Observation.user_id == user_id,
                Observation.external_id == f"checkin:{day}:{kind}",
            )
        )
        if previous is not None:
            db.delete(previous)
    db.flush()


def list_checkins(db: Session, user_id: uuid.UUID, start: date, end: date) -> list[CheckinOut]:
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [c for day in days if (c := checkin_out(db, user_id, day)) is not None]


# --- load -----------------------------------------------------------------------------


def _sets_by_day(sessions: list[WorkoutSession]) -> dict[date, int]:
    counted: dict[date, int] = defaultdict(int)
    for s in sessions:
        counted[s.local_date] += sum(1 for x in s.sets if x.set_type == "working")
    return counted


def _load_now(sessions: list[WorkoutSession], day: date, first_ever: date | None) -> LoadNow:
    """`sessions` cover the 35 days before `day`. Today's own training is not counted:
    readiness is about what the user brings into today."""
    by_day = _sets_by_day(sessions)
    yesterday = day - timedelta(days=1)

    def total(first: date, last: date) -> int:
        return sum(n for d, n in by_day.items() if first <= d <= last)

    recent = total(day - timedelta(days=7), yesterday)
    prior = total(day - timedelta(days=35), day - timedelta(days=8))
    # A weekly average needs weeks to average over.
    known = first_ever is not None and first_ever <= day - timedelta(days=28)
    average = round(prior / 4, 1) if known else None
    streak = 0
    while by_day.get(yesterday - timedelta(days=streak)):
        streak += 1
    trained = [d for d in by_day if d < day]
    return LoadNow(
        working_sets_last_7_days=recent,
        weekly_average_prior_4_weeks=average,
        ratio=round(recent / average, 2) if average else None,
        consecutive_training_days=streak,
        days_since_last_session=(day - max(trained)).days if trained else None,
    )


def _first_session(db: Session, user_id: uuid.UUID) -> date | None:
    return db.scalar(
        select(WorkoutSession.local_date)
        .where(WorkoutSession.user_id == user_id)
        .order_by(WorkoutSession.local_date)
        .limit(1)
    )


def _load_signals(load: LoadNow) -> list[Signal]:
    found = []
    if load.ratio is not None and load.ratio > 1.3 and load.working_sets_last_7_days >= 20:
        found.append(
            Signal(
                code="load_spike",
                severity="strong" if load.ratio > 1.5 else "notable",
                message=f"{load.working_sets_last_7_days} working sets in the last 7 days, "
                f"{load.ratio:.1f}x your recent weekly average of "
                f"{load.weekly_average_prior_4_weeks:g}",
            )
        )
    if load.consecutive_training_days >= 4:
        found.append(
            Signal(
                code="consecutive_training_days",
                severity="strong" if load.consecutive_training_days >= 6 else "notable",
                message=f"trained {load.consecutive_training_days} days in a row without a rest day",
            )
        )
    return found


def training_load(db: Session, user_id: uuid.UUID, end: date, weeks: int = 8) -> TrainingLoad:
    start = end - timedelta(days=weeks * 7 - 1)
    sessions = training.list_sessions(db, user_id, min(start, end - timedelta(days=35)), end)
    rows = []
    for i in range(weeks):
        first = start + timedelta(days=7 * i)
        last = first + timedelta(days=6)
        mine = [s for s in sessions if first <= s.local_date <= last]
        working = [x for s in mine for x in s.sets if x.set_type == "working"]
        rpes = [s.session_rpe for s in mine if s.session_rpe is not None]
        rows.append(
            LoadWeek(
                start=first,
                end=last,
                sessions=len(mine),
                working_sets=len(working),
                volume_kg=round(
                    sum(x.reps * x.weight_kg for x in working if x.reps and x.weight_kg), 1
                ),
                mean_session_rpe=round(mean(rpes), 1) if rpes else None,
            )
        )
    # "Now" here includes `end` itself: this is a look back, not a morning reading.
    tomorrow = end + timedelta(days=1)
    now = _load_now(sessions, tomorrow, _first_session(db, user_id))

    recent: dict[str, int] = defaultdict(int)
    prior: dict[str, int] = defaultdict(int)
    last_trained: dict[str, date] = {}
    for s in sessions:
        for x in s.sets:
            if x.set_type != "working":
                continue
            for group in x.exercise.muscle_groups:
                last_trained[group] = max(last_trained.get(group, s.local_date), s.local_date)
                if s.local_date > end - timedelta(days=7):
                    recent[group] += 1
                elif s.local_date > end - timedelta(days=35):
                    prior[group] += 1
    groups = [
        MuscleLoad(
            muscle_group=g,
            working_sets_last_7_days=recent[g],
            weekly_average_prior_4_weeks=round(prior[g] / 4, 1),
            days_since_trained=(end - last_trained[g]).days,
        )
        for g in sorted(last_trained)
    ]
    signals = _load_signals(now)
    for g in groups:
        if g.days_since_trained >= 14 and g.weekly_average_prior_4_weeks >= 2:
            signals.append(
                Signal(
                    code="muscle_group_untrained",
                    severity="notable",
                    message=f"{g.muscle_group} has not been trained for {g.days_since_trained} "
                    f"days (it averaged {g.weekly_average_prior_4_weeks:g} sets a week before)",
                )
            )
    return TrainingLoad(weeks=rows, now=now, muscle_groups=groups, signals=signals)


# --- readiness ------------------------------------------------------------------------


def _measured(db: Session, user_id: uuid.UUID, kind: str, day: date, factor: float) -> Measured:
    values = _by_day(db, user_id, kind, day - timedelta(days=BASELINE_DAYS), day)
    today = values.pop(day, None)
    history = list(values.values())
    enough = len(history) >= MIN_BASELINE_READINGS
    return Measured(
        value=None if today is None else round(today / factor, 2),
        baseline=round(mean(history) / factor, 2) if enough else None,
        baseline_readings=len(history),
    )


def readiness(db: Session, user_id: uuid.UUID, day: date) -> Readiness:
    sleep = _measured(db, user_id, "sleep_duration", day, 60.0)
    rhr = _measured(db, user_id, "resting_heart_rate", day, 1.0)
    hrv = _measured(db, user_id, "heart_rate_variability", day, 1.0)
    checkin = checkin_out(db, user_id, day)
    sessions = training.list_sessions(db, user_id, day - timedelta(days=35), day)
    load = _load_now(sessions, day, _first_session(db, user_id))

    signals: list[Signal] = []

    def add(code: str, strong: bool, message: str) -> None:
        signals.append(
            Signal(code=code, severity="strong" if strong else "notable", message=message)
        )

    if sleep.value is not None:
        if sleep.value < 6:
            add("short_sleep", sleep.value < 5, f"slept {sleep.value:g} h last night")
        elif sleep.baseline is not None and sleep.value <= sleep.baseline - 1:
            add("short_sleep", False,
                f"slept {sleep.value:g} h, against your usual {sleep.baseline:.1f} h")  # fmt: skip
    nights = _by_day(db, user_id, "sleep_duration", day - timedelta(days=2), day)
    if len(nights) == 3 and mean(nights.values()) / 60 < 6.5:
        add("sleep_debt", False,
            f"averaged {mean(nights.values()) / 60:.1f} h of sleep over the last 3 nights")  # fmt: skip
    if rhr.value is not None and rhr.baseline is not None and rhr.value >= rhr.baseline + 5:
        add("elevated_resting_heart_rate", rhr.value >= rhr.baseline + 8,
            f"resting heart rate {rhr.value:g} bpm, against your usual {rhr.baseline:.0f}")  # fmt: skip
    if hrv.value is not None and hrv.baseline is not None and hrv.value <= hrv.baseline * 0.85:
        add("low_heart_rate_variability", hrv.value <= hrv.baseline * 0.75,
            f"HRV {hrv.value:g} ms, against your usual {hrv.baseline:.0f}")  # fmt: skip
    if checkin is not None:
        if checkin.soreness is not None and checkin.soreness >= 4:
            add(
                "high_soreness",
                checkin.soreness == 5,
                f"you rated soreness {checkin.soreness} of 5",
            )
        if checkin.energy is not None and checkin.energy <= 2:
            add("low_energy", checkin.energy == 1, f"you rated energy {checkin.energy} of 5")
        if checkin.stress is not None and checkin.stress >= 4:
            add("high_stress", checkin.stress == 5, f"you rated stress {checkin.stress} of 5")
        if checkin.sleep_quality is not None and checkin.sleep_quality <= 2:
            add("poor_sleep_quality", checkin.sleep_quality == 1,
                f"you rated sleep quality {checkin.sleep_quality} of 5")  # fmt: skip
    signals += _load_signals(load)

    yesterday = nutrition_analytics.daily(
        db, user_id, day - timedelta(days=1), day - timedelta(days=1)
    )[0]
    logged_fully = yesterday.status == "complete" or yesterday.meal_count >= 3
    if (
        logged_fully
        and yesterday.totals is not None
        and yesterday.totals.kcal is not None
        and yesterday.target is not None
        and yesterday.target.kcal
        and yesterday.totals.kcal < 0.7 * yesterday.target.kcal
    ):
        add("low_intake_yesterday", False,
            f"ate {yesterday.totals.kcal:.0f} kcal yesterday against a target of "
            f"{yesterday.target.kcal:.0f}")  # fmt: skip

    rated = checkin is not None and any(getattr(checkin, r) is not None for r in _RATINGS)
    known = sum([sleep.value is not None, rhr.value is not None, hrv.value is not None, rated,
                 bool(sessions)])  # fmt: skip
    missing = []
    if sleep.value is None:
        missing.append("last night's sleep")
    if not rated:
        missing.append("today's check-in (energy, soreness, stress)")
    if rhr.value is None and hrv.value is None:
        missing.append("resting heart rate or HRV")
    elif (rhr.value is not None and rhr.baseline is None) or (
        hrv.value is not None and hrv.baseline is None
    ):
        missing.append(f"{MIN_BASELINE_READINGS} earlier heart readings to compare against")

    strong = sum(s.severity == "strong" for s in signals)
    notable = len(signals) - strong
    if strong >= 2 or (strong == 1 and notable >= 2):
        status, text = (
            "rest_suggested",
            "Several signals point to poor recovery; a rest day or very light activity is the cautious choice.",
        )
    elif strong == 1 or notable >= 2:
        status, text = (
            "caution",
            "Some signals point to incomplete recovery; consider less volume or intensity today.",
        )
    elif signals:
        status, text = "ready", "One minor signal; nothing that argues against training as planned."
    elif known >= 2:
        status, text = "ready", "Nothing in your data argues against training as planned."
    else:
        status, text = "unknown", "Not enough is on record for today to say anything useful."
    return Readiness(
        date=day, status=status, summary=text, signals=signals, sleep_hours=sleep,
        resting_heart_rate=rhr, heart_rate_variability=hrv, checkin=checkin, load=load,
        missing=missing,
    )  # fmt: skip
