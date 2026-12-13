import uuid
from datetime import date, timedelta

from pydantic import BaseModel, Field

from fitness.agent.tools.base import DateRange, NoArgs, ToolContext, check_range, dump, tool
from fitness.profiles.service import today
from fitness.training import analytics, service
from fitness.training.schemas import (
    ExerciseCreate,
    ExerciseOut,
    Modality,
    ProgramCreate,
    ProgramUpdate,
    SessionCreate,
    TemplateIn,
)


class Window(BaseModel):
    window_days: int = Field(default=7, ge=1, le=366)
    end: date | None = Field(default=None, description="Last day of the window. Default: today.")


class ExerciseQuery(BaseModel):
    query: str | None = Field(default=None, max_length=100)
    modality: Modality | None = None


class ExerciseRef(BaseModel):
    exercise_id: uuid.UUID


class TemplateRef(BaseModel):
    template_id: uuid.UUID


class ProgramChange(ProgramUpdate):
    program_id: uuid.UUID


@tool(
    "get_training_summary",
    "Training frequency, working sets, volume, distance, sets per muscle group and plan "
    "adherence over a window.",
    Window,
)
def get_training_summary(ctx: ToolContext, args: Window):
    end = args.end or today(ctx.db, ctx.user_id)
    return dump(
        analytics.summary(ctx.db, ctx.user_id, end - timedelta(days=args.window_days - 1), end)
    )


@tool(
    "list_workouts",
    "Workout sessions actually performed in a date range, with every set and, where the "
    "session had a plan, planned-vs-completed adherence.",
    DateRange,
)
def list_workouts(ctx: ToolContext, args: DateRange):
    check_range(args.start, args.end)
    sessions = service.list_sessions(ctx.db, ctx.user_id, args.start, args.end)
    return [dump(analytics.session_out(s)) for s in sessions]


@tool("list_exercises", "Search the user's exercise catalog. Returns exercise ids.", ExerciseQuery)
def list_exercises(ctx: ToolContext, args: ExerciseQuery):
    found = service.list_exercises(ctx.db, ctx.user_id, q=args.query, modality=args.modality)
    return [dump(ExerciseOut.model_validate(e)) for e in found]


@tool(
    "get_exercise_progress",
    "Per-session history and all-time records for one exercise (top weight, estimated 1RM, "
    "volume, distance, pace). Estimated 1RM is an estimate, not a tested max.",
    ExerciseRef,
)
def get_exercise_progress(ctx: ToolContext, args: ExerciseRef):
    exercise = service.get_exercise(ctx.db, ctx.user_id, args.exercise_id)
    return dump(analytics.exercise_progress(ctx.db, exercise))


@tool(
    "get_training_plan",
    "The user's training programs (with the active one's slot sequence), the next workout "
    "due in the active program, and the names and ids of all workout templates.",
    NoArgs,
)
def get_training_plan(ctx: ToolContext, args: NoArgs):
    active = service.active_program(ctx.db, ctx.user_id)
    return {
        "programs": [
            dump(service.program_out(ctx.db, p)) for p in service.list_programs(ctx.db, ctx.user_id)
        ],
        "next_workout": dump(service.next_workout(ctx.db, active)) if active else None,
        "templates": [
            {"id": str(t.id), "name": t.name} for t in service.list_templates(ctx.db, ctx.user_id)
        ],
    }


@tool("get_workout_template", "One workout template with its exercises and targets.", TemplateRef)
def get_workout_template(ctx: ToolContext, args: TemplateRef):
    return dump(service.template_out(service.get_template(ctx.db, ctx.user_id, args.template_id)))


@tool(
    "create_exercise",
    "Add an exercise to the user's catalog when list_exercises does not find it.",
    ExerciseCreate,
    policy="auto",
    summarize=lambda a: f"Add exercise '{a.name}'",
)
def create_exercise(ctx: ToolContext, args: ExerciseCreate):
    return dump(ExerciseOut.model_validate(service.create_exercise(ctx.db, ctx.user_id, args)))


@tool(
    "create_workout_template",
    "Create a reusable workout template (a named list of exercises with targets).",
    TemplateIn,
    policy="approval",
    summarize=lambda a: f"Create workout template '{a.name}' ({len(a.exercises)} exercises)",
)
def create_workout_template(ctx: ToolContext, args: TemplateIn):
    return dump(service.template_out(service.create_template(ctx.db, ctx.user_id, args)))


@tool(
    "create_training_program",
    "Create a training program: an ordered, repeating sequence of workout templates and "
    "rest days (template_id null). Not tied to weekdays.",
    ProgramCreate,
    policy="approval",
    summarize=lambda a: (
        f"Create training program '{a.name}' ({len(a.days)}-slot cycle)"
        + (" and make it active" if a.activate else "")
    ),
)
def create_training_program(ctx: ToolContext, args: ProgramCreate):
    return dump(service.program_out(ctx.db, service.create_program(ctx.db, ctx.user_id, args)))


@tool(
    "update_training_program",
    "Rename a training program or replace its slot sequence (which starts a new version).",
    ProgramChange,
    policy="approval",
    summarize=lambda a: (
        "Change training program" + (" sequence" if a.days is not None else " details")
    ),
)
def update_training_program(ctx: ToolContext, args: ProgramChange):
    update = ProgramUpdate(**args.model_dump(exclude={"program_id"}, exclude_unset=True))
    program = service.update_program(ctx.db, ctx.user_id, args.program_id, update)
    return dump(service.program_out(ctx.db, program))


def _workout_summary(a: SessionCreate) -> str:
    return f"Log workout{f' {a.name!r}' if a.name else ''} with {len(a.sets)} sets"


@tool(
    "log_workout",
    "Log a workout the user says they did. Find each exercise_id with list_exercises first "
    "(create_exercise if it is missing). One entry per set; weight_kg is kilograms, so "
    "convert pounds. Only log sets the user actually reported; never "
    "fill in planned sets as done. Leave rpe, session_rpe, duration and notes unset unless "
    "the user stated them; never guess an effort rating. "
    "Link it to its plan with program_day_id (from "
    "get_training_plan's next_workout) or template_id when it followed one.",
    SessionCreate,
    policy="approval",
    configurable=True,
    summarize=_workout_summary,
)
def log_workout(ctx: ToolContext, args: SessionCreate):
    session, _ = service.log_session(ctx.db, ctx.user_id, args, ctx.idempotency_key)
    return dump(analytics.session_out(session))
