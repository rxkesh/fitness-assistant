import uuid
from datetime import date, datetime

from sqlalchemy import ForeignKey, Index, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class Exercise(IdMixin, TimestampMixin, Base):
    """An atomic activity (incline bench press, easy run). Modality decides which
    measurements a logged set must carry."""

    __tablename__ = "exercises"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    modality: Mapped[str]  # strength | bodyweight | cardio | mobility | sport
    muscle_groups: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    equipment: Mapped[str | None]
    # Exercises with logged history are archived, never deleted, so history stays intact.
    archived_at: Mapped[datetime | None]


class WorkoutTemplate(IdMixin, TimestampMixin, Base):
    """A reusable group of exercises with targets (push day)."""

    __tablename__ = "workout_templates"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    notes: Mapped[str | None]

    exercises: Mapped[list[TemplateExercise]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="TemplateExercise.position"
    )


class TargetColumns:
    target_sets: Mapped[int] = mapped_column(server_default="1")
    target_reps_min: Mapped[int | None]
    target_reps_max: Mapped[int | None]
    target_weight_kg: Mapped[float | None]
    target_duration_s: Mapped[float | None]
    target_distance_m: Mapped[float | None]
    target_rpe: Mapped[float | None]


class TemplateExercise(IdMixin, TargetColumns, Base):
    __tablename__ = "template_exercises"

    template_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_templates.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int]
    notes: Mapped[str | None]

    exercise: Mapped[Exercise] = relationship(lazy="joined")


class TrainingProgram(IdMixin, TimestampMixin, Base):
    """A structured regimen: an ordered, repeating sequence of workouts and rest days.

    The sequence is not tied to weekdays. Changing it creates a new immutable version, so
    past sessions keep pointing at the plan that was in force when they were done.
    """

    __tablename__ = "training_programs"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str]
    description: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="inactive")  # active | inactive
    current_version: Mapped[int] = mapped_column(server_default="1")


class ProgramVersion(IdMixin, Base):
    __tablename__ = "program_versions"
    __table_args__ = (UniqueConstraint("program_id", "version"),)

    program_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("training_programs.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    days: Mapped[list[ProgramDay]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="ProgramDay.position"
    )


class ProgramDay(IdMixin, Base):
    """One slot in a program's repeating sequence: a workout or a rest day."""

    __tablename__ = "program_days"

    program_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("program_versions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    position: Mapped[int]
    label: Mapped[str | None]
    is_rest: Mapped[bool]
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_templates.id", ondelete="SET NULL")
    )

    template: Mapped[WorkoutTemplate | None] = relationship(lazy="joined")


class WorkoutSession(IdMixin, TimestampMixin, Base):
    """A workout that actually happened."""

    __tablename__ = "workout_sessions"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key"),
        Index("ix_workout_sessions_user_local_date", "user_id", "local_date"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    local_date: Mapped[date]  # user's calendar day at log time, as for meals
    name: Mapped[str | None]
    notes: Mapped[str | None]
    session_rpe: Mapped[float | None]
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_templates.id", ondelete="SET NULL")
    )
    program_day_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("program_days.id", ondelete="SET NULL"), index=True
    )
    # What was intended, copied from the template when the session was created. Comparing
    # it with the logged sets gives planned-vs-actual even after the template changes.
    plan: Mapped[list[dict] | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str | None]

    sets: Mapped[list[ExerciseSet]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="ExerciseSet.position"
    )


class ExerciseSet(IdMixin, Base):
    """One performed effort. Typed, nullable measurement columns cover lifting (reps,
    weight), cardio (distance, duration) and timed work alike; NULL means not recorded."""

    __tablename__ = "exercise_sets"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_sessions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int]  # order within the session
    set_number: Mapped[int]  # order within this exercise in the session
    set_type: Mapped[str] = mapped_column(server_default="working")  # working | warmup
    reps: Mapped[int | None]
    weight_kg: Mapped[float | None]
    duration_s: Mapped[float | None]
    distance_m: Mapped[float | None]
    rpe: Mapped[float | None]

    exercise: Mapped[Exercise] = relationship(lazy="joined")
