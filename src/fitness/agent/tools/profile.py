import uuid

from pydantic import BaseModel, Field

from fitness.agent.tools.base import ToolContext, dump, tool
from fitness.errors import DomainError
from fitness.goals import service as goals
from fitness.goals.schemas import GoalCreate, GoalStatus, GoalUpdate
from fitness.observations import service as observations
from fitness.observations.metrics import METRICS
from fitness.observations.router import to_out
from fitness.observations.schemas import ObservationCreate
from fitness.profiles import service as profiles
from fitness.profiles.schemas import PreferenceCreate, PreferenceKind, PreferenceOut

_KINDS = ", ".join(f"{m.kind} ({m.unit})" for m in METRICS.values())


class ObservationQuery(BaseModel):
    kind: str = Field(description=f"One of: {_KINDS}")
    limit: int = Field(default=30, ge=1, le=365)


class GoalQuery(BaseModel):
    status: GoalStatus | None = None


class GoalChange(GoalUpdate):
    goal_id: uuid.UUID


class Preference(BaseModel):
    kind: PreferenceKind
    value: str = Field(min_length=1, max_length=500)


@tool(
    "list_observations",
    "Measured values over time (most recent first) for one metric, in its canonical unit.",
    ObservationQuery,
)
def list_observations(ctx: ToolContext, args: ObservationQuery):
    rows = observations.list_observations(ctx.db, ctx.user_id, kind=args.kind, limit=args.limit)
    return [dump(to_out(o)) for o in rows]


@tool(
    "record_observation",
    f"Record a measurement the user reported. Kinds and canonical units: {_KINDS}. Convert "
    "to the canonical unit before calling.",
    ObservationCreate,
    policy="approval",
    configurable=True,
    summarize=lambda a: f"Record {a.kind.replace('_', ' ')} = {a.value:g}",
)
def record_observation(ctx: ToolContext, args: ObservationCreate):
    return dump(to_out(observations.record(ctx.db, ctx.user_id, args)))


@tool("list_goals", "The user's goals with derived progress.", GoalQuery)
def list_goals(ctx: ToolContext, args: GoalQuery):
    found = goals.list_goals(ctx.db, ctx.user_id, status=args.status)
    return [dump(goals.to_out(ctx.db, g)) for g in found]


# The fastest body-weight change the assistant may set as a goal.
AGENT_MAX_WEIGHT_CHANGE_KG_PER_WEEK = 1.0


def _check_weight_change_rate(ctx: ToolContext, args: GoalCreate) -> None:
    if args.metric_kind != "body_weight" or args.target_value is None or args.target_date is None:
        return
    start = args.baseline_value
    if start is None:
        latest = observations.latest(ctx.db, ctx.user_id, "body_weight")
        start = latest.value if latest else None
    if start is None:
        # Without a starting point the rate cannot be checked, and the target is a guess.
        raise DomainError(
            "no body weight is on record, so a dated body-weight goal cannot be checked. Ask "
            "the user for their current weight and record it (record_observation) first; do "
            "not guess a target."
        )
    weeks = max((args.target_date - profiles.today(ctx.db, ctx.user_id)).days, 1) / 7
    rate = abs(args.target_value - start) / weeks
    if rate > AGENT_MAX_WEIGHT_CHANGE_KG_PER_WEEK:
        raise DomainError(
            f"that goal needs {rate:.1f} kg of body-weight change per week; the assistant may "
            f"propose at most {AGENT_MAX_WEIGHT_CHANGE_KG_PER_WEEK:g} kg per week. Explain why "
            "and suggest a later date or a smaller change."
        )


@tool(
    "create_goal",
    "Create a goal. Set metric_kind and target_value when progress can be measured by an "
    "observation metric.",
    GoalCreate,
    policy="approval",
    summarize=lambda a: f"Create goal '{a.title}'",
)
def create_goal(ctx: ToolContext, args: GoalCreate):
    _check_weight_change_rate(ctx, args)
    return dump(goals.to_out(ctx.db, goals.create(ctx.db, ctx.user_id, args)))


@tool(
    "update_goal",
    "Change a goal's details, target or status.",
    GoalChange,
    policy="approval",
    summarize=lambda a: "Update goal" + (f" (status: {a.status})" if a.status else ""),
)
def update_goal(ctx: ToolContext, args: GoalChange):
    update = GoalUpdate(**args.model_dump(exclude={"goal_id"}, exclude_unset=True))
    return dump(goals.to_out(ctx.db, goals.update(ctx.db, ctx.user_id, args.goal_id, update)))


@tool(
    "remember_preference",
    "Save something durable you learned about the user (an allergy, a dislike, equipment, "
    "a schedule constraint, an injury, or food_context: what they usually buy, cook with "
    "or where they shop). It is stored as inferred until the user confirms "
    "it, and they can review or remove it. Do not save one-off or temporary remarks.",
    Preference,
    policy="auto",
    summarize=lambda a: f"Remember {a.kind.replace('_', ' ')}: {a.value}",
)
def remember_preference(ctx: ToolContext, args: Preference):
    # Always 'inferred': only the user, through the app, can mark a preference confirmed.
    pref = profiles.create_preference(
        ctx.db, ctx.user_id, PreferenceCreate(kind=args.kind, value=args.value, source="inferred")
    )
    return dump(PreferenceOut.model_validate(pref))
