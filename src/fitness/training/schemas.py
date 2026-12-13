import uuid
from datetime import date, datetime
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

Modality = Literal["strength", "bodyweight", "cardio", "mobility", "sport"]
SetType = Literal["working", "warmup"]
Rpe = Field(default=None, ge=1, le=10)

# --- exercises ------------------------------------------------------------------------


class ExerciseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    modality: Modality
    muscle_groups: list[str] = Field(default=[], max_length=10)
    equipment: str | None = Field(default=None, max_length=100)


class ExerciseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    muscle_groups: list[str] | None = Field(default=None, max_length=10)
    equipment: str | None = Field(default=None, max_length=100)
    archived: bool | None = None


class ExerciseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    modality: str
    muscle_groups: list[str]
    equipment: str | None
    archived_at: datetime | None


# --- templates ------------------------------------------------------------------------


class Targets(BaseModel):
    target_sets: int = Field(default=1, ge=1, le=50)
    target_reps_min: int | None = Field(default=None, ge=1, le=1000)
    target_reps_max: int | None = Field(default=None, ge=1, le=1000)
    target_weight_kg: float | None = Field(default=None, ge=0, le=1000)
    target_duration_s: float | None = Field(default=None, gt=0, le=86_400)
    target_distance_m: float | None = Field(default=None, gt=0, le=1_000_000)
    target_rpe: float | None = Rpe


class TemplateExerciseIn(Targets):
    exercise_id: uuid.UUID
    notes: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _rep_range(self) -> Self:
        lo, hi = self.target_reps_min, self.target_reps_max
        if lo is not None and hi is not None and hi < lo:
            raise ValueError("target_reps_max must not be below target_reps_min")
        return self


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    exercises: list[TemplateExerciseIn] = Field(min_length=1, max_length=50)


class TemplateExerciseOut(Targets):
    exercise_id: uuid.UUID
    exercise_name: str
    notes: str | None


class TemplateOut(BaseModel):
    id: uuid.UUID
    name: str
    notes: str | None
    exercises: list[TemplateExerciseOut]


# --- programs -------------------------------------------------------------------------


class ProgramDayIn(BaseModel):
    """A workout slot (template_id set) or a rest day (template_id null)."""

    template_id: uuid.UUID | None = None
    label: str | None = Field(default=None, max_length=100)


class ProgramCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    days: list[ProgramDayIn] = Field(min_length=1, max_length=60)
    activate: bool = True


class ProgramUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    # Providing days starts a new version; earlier sessions stay on the old one.
    days: list[ProgramDayIn] | None = Field(default=None, min_length=1, max_length=60)


class ProgramDayOut(BaseModel):
    id: uuid.UUID
    position: int
    label: str | None
    is_rest: bool
    template_id: uuid.UUID | None
    template_name: str | None


class ProgramOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    status: str
    version: int
    days: list[ProgramDayOut]


class NextWorkout(BaseModel):
    program_id: uuid.UUID
    program_name: str
    day: ProgramDayOut
    rest_days_before: int  # rest slots between the last completed workout and this one
    last_session_date: date | None


# --- sessions -------------------------------------------------------------------------


class SetIn(BaseModel):
    exercise_id: uuid.UUID
    set_type: SetType = "working"
    reps: int | None = Field(default=None, ge=0, le=10_000)
    weight_kg: float | None = Field(default=None, ge=0, le=1000)
    duration_s: float | None = Field(default=None, gt=0, le=86_400 * 2)
    distance_m: float | None = Field(default=None, gt=0, le=1_000_000)
    rpe: float | None = Rpe


class SessionIn(BaseModel):
    started_at: AwareDatetime | None = None  # defaults to now
    ended_at: AwareDatetime | None = None
    name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    session_rpe: float | None = Rpe
    # May be empty: a session can be opened first and filled in with PUT.
    sets: list[SetIn] = Field(default=[], max_length=500)

    @model_validator(mode="after")
    def _times(self) -> Self:
        if self.started_at and self.ended_at and self.ended_at < self.started_at:
            raise ValueError("ended_at must not be before started_at")
        return self


class SessionCreate(SessionIn):
    """Optionally links the session to its plan: a slot of the active program (from
    `GET /programs/{id}/next`) or a bare template. The plan is fixed at creation."""

    template_id: uuid.UUID | None = None
    program_day_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_link(self) -> Self:
        if self.template_id is not None and self.program_day_id is not None:
            raise ValueError("give template_id or program_day_id, not both")
        return self


class SetOut(BaseModel):
    id: uuid.UUID
    exercise_id: uuid.UUID
    exercise_name: str
    set_number: int
    set_type: str
    reps: int | None
    weight_kg: float | None
    duration_s: float | None
    distance_m: float | None
    rpe: float | None


class PlannedExercise(Targets):
    exercise_id: uuid.UUID
    exercise_name: str


class ExerciseAdherence(BaseModel):
    exercise_id: uuid.UUID
    exercise_name: str
    planned_sets: int
    completed_sets: int  # working sets actually logged


class PlanAdherence(BaseModel):
    planned_sets: int
    completed_sets: int  # counted up to the plan; extra sets do not offset skipped ones
    fraction: float
    exercises: list[ExerciseAdherence]
    added_exercises: list[str]  # performed but not in the plan


class PersonalRecord(BaseModel):
    exercise_id: uuid.UUID
    exercise_name: str
    kind: Literal["max_weight", "estimated_1rm"]
    value: float
    previous: float


class SessionOut(BaseModel):
    id: uuid.UUID
    started_at: datetime
    ended_at: datetime | None
    local_date: date
    logged_at: datetime
    name: str | None
    notes: str | None
    session_rpe: float | None
    template_id: uuid.UUID | None
    program_day_id: uuid.UUID | None
    sets: list[SetOut]
    plan: list[PlannedExercise] | None
    adherence: PlanAdherence | None  # null when the session had no plan
    # Only computed for single-session responses; null in lists.
    personal_records: list[PersonalRecord] | None = None


# --- analytics ------------------------------------------------------------------------


class Record(BaseModel):
    value: float
    date: date
    session_id: uuid.UUID


class ExerciseSessionStats(BaseModel):
    session_id: uuid.UUID
    date: date
    working_sets: int
    total_reps: int | None
    volume_kg: float | None  # sum of reps x weight
    top_weight_kg: float | None
    best_estimated_1rm_kg: float | None
    distance_m: float | None
    duration_s: float | None


class ExerciseProgress(BaseModel):
    exercise: ExerciseOut
    # Present only for records the logged data can support.
    records: dict[str, Record]
    sessions: list[ExerciseSessionStats]  # oldest first


class TrainingSummary(BaseModel):
    start: date
    end: date
    sessions: int
    days_trained: int
    sessions_per_week: float
    working_sets: int
    volume_kg: float
    distance_m: float
    # Wall-clock time, over the sessions that recorded an end time only.
    session_duration_s: float
    sessions_with_duration: int
    working_sets_by_muscle_group: dict[str, int]
    plan_adherence: PlanAdherence | None  # aggregated over sessions that had a plan
