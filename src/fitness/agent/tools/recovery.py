from datetime import date as Day
from datetime import timedelta
from typing import Literal  # models below have a field named `date`

from pydantic import BaseModel, Field

from fitness.agent.tools.base import ToolContext, dump, tool
from fitness.coaching import service as coaching
from fitness.errors import DomainError
from fitness.profiles import service as profiles
from fitness.recovery import service
from fitness.recovery.schemas import CheckinIn


class DayRef(BaseModel):
    date: Day | None = Field(default=None, description="Omit for today.")


class LoadQuery(BaseModel):
    weeks: int = Field(default=6, ge=1, le=26)


class WeekRef(BaseModel):
    which: Literal["this_week", "last_week"] = Field(
        default="this_week",
        description="this_week: the week in progress. last_week: the most recent finished "
        "Monday-to-Sunday week (use it for 'last week', even on a Sunday).",
    )
    week_of: Day | None = Field(
        default=None, description="Only for an older week: any day in it. Overrides `which`."
    )


class AgentCheckin(CheckinIn):
    date: Day | None = Field(default=None, description="The day it is about. Omit for today.")


def _day(ctx: ToolContext, day: Day | None) -> Day:
    today = profiles.today(ctx.db, ctx.user_id)
    if day is not None and day > today:
        raise DomainError("that day has not happened yet")
    return day or today


@tool(
    "get_readiness",
    "What the user's own data says about training on a day: sleep, heart readings and "
    "their check-in against their recent normal, plus recent training load. Rule-based; "
    "quote its signals and say what is missing. Not a medical assessment.",
    DayRef,
)
def get_readiness(ctx: ToolContext, args: DayRef):
    return dump(service.readiness(ctx.db, ctx.user_id, _day(ctx, args.date)))


@tool(
    "get_training_load",
    "Training week by week, the last 7 days against the 4 weeks before, consecutive "
    "training days, and each muscle group's recent work.",
    LoadQuery,
)
def get_training_load(ctx: ToolContext, args: LoadQuery):
    today = profiles.today(ctx.db, ctx.user_id)
    return dump(service.training_load(ctx.db, ctx.user_id, today, args.weeks))


@tool(
    "get_week_review",
    "One Monday-to-Sunday week computed from the user's records: nutrition, training, "
    "body weight, recovery, goals, and findings drawn by rules. Use it for 'how was my "
    "week'. Null means unknown, not zero.",
    WeekRef,
)
def get_week_review(ctx: ToolContext, args: WeekRef):
    today = profiles.today(ctx.db, ctx.user_id)
    day = args.week_of or (today - timedelta(days=7) if args.which == "last_week" else today)
    return dump(coaching.week(ctx.db, ctx.user_id, day))


@tool(
    "log_recovery_checkin",
    "Record how the user says they feel on a day: sleep_quality, energy, soreness, stress "
    "(each 1 to 5; soreness and stress 5 = worst, energy and sleep_quality 5 = best), a "
    "note, and if they said them: sleep_hours, resting_heart_rate, heart_rate_variability. "
    "Only fill what the user actually said; never guess a rating from their tone.",
    AgentCheckin,
    policy="approval",
    configurable=True,
    summarize=lambda a: (
        "Record a recovery check-in: "
        + ", ".join(
            f"{k.replace('_', ' ')} {v:g}" if isinstance(v, int | float) else k
            for k, v in a.model_dump(exclude_unset=True, exclude_none=True).items()
            if k != "date"
        )
    ),  # fmt: skip
)
def log_recovery_checkin(ctx: ToolContext, args: AgentCheckin):
    day = _day(ctx, args.date)
    data = CheckinIn(**args.model_dump(exclude_unset=True, exclude={"date"}))
    if not data.model_fields_set:
        raise DomainError("nothing to record: give at least one rating, a note or a measurement")
    service.save_checkin(ctx.db, ctx.user_id, day, data)
    return dump(service.checkin_out(ctx.db, ctx.user_id, day))
