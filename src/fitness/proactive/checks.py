"""What the app looks for on its own.

Each check reads the user's records and returns notices to leave in their inbox. A
check never changes anything else: it does not log, schedule, re-plan or approve. The
one thing a run stores besides notices is the weekly review, which is itself only a
snapshot of computed facts.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.agent.models import ProposedAction
from fitness.coaching import service as coaching
from fitness.coaching.models import CoachingReview
from fitness.integrations.inference.provider import InferenceProvider
from fitness.meal_planning import service as meal_planning
from fitness.meal_planning.models import MealPlan
from fitness.nutrition import service as nutrition
from fitness.nutrition.models import Meal
from fitness.observations import service as observations
from fitness.proactive.schemas import Settings
from fitness.recovery import service as recovery
from fitness.scheduling import service as scheduling
from fitness.training import service as training

BRIEFING_WINDOW = timedelta(hours=4)  # a morning briefing is not written in the evening
MISSED_AFTER = timedelta(hours=2)  # leave time to log a workout before calling it missed
WEIGH_IN_DAYS = 7
LOGGING_GAP_DAYS = 2


@dataclass
class Notice:
    kind: str
    dedupe_key: str
    title: str
    body: str
    data: dict = field(default_factory=dict)


@dataclass
class Context:
    db: Session
    user_id: uuid.UUID
    now: datetime  # timezone-aware
    tz: ZoneInfo
    settings: Settings
    inference: InferenceProvider | None = None

    @property
    def local(self) -> datetime:
        return self.now.astimezone(self.tz)

    @property
    def today(self) -> date:
        return self.local.date()


def _clock(value: datetime, tz: ZoneInfo) -> str:
    return f"{value.astimezone(tz):%H:%M}"


def _events(ctx: Context, start: date, end: date, kind: str | None = None):
    found = scheduling.list_events(ctx.db, ctx.user_id, start, end)
    return [e for e in found if e.status == "planned" and (kind is None or e.kind == kind)]


def morning_briefing(ctx: Context) -> list[Notice]:
    start = datetime.combine(ctx.today, ctx.settings.morning_time, ctx.tz)
    if not start <= ctx.local < start + BRIEFING_WINDOW:
        return []
    lines = []
    ready = recovery.readiness(ctx.db, ctx.user_id, ctx.today)
    if ready.status != "unknown":
        lines.append(f"Readiness: {ready.status.replace('_', ' ')}. {ready.summary}")
        lines += [f"  - {s.message}" for s in ready.signals]
    events = [e for e in _events(ctx, ctx.today, ctx.today) if e.ends_at > ctx.now]
    for e in events:
        lines.append(f"{_clock(e.starts_at, ctx.tz)} {e.title}")
    if not any(e.kind == "workout" for e in events):
        program = training.active_program(ctx.db, ctx.user_id)
        up_next = training.next_workout(ctx.db, program) if program else None
        if up_next is not None:
            name = up_next.day.template_name or up_next.day.label
            if name:
                lines.append(f"Next in {up_next.program_name}: {name} (not scheduled)")
    meals = meal_planning.planned_brief(ctx.db, ctx.user_id, ctx.today)
    if meals:
        lines.append("Planned meals: " + "; ".join(f"{m['slot']}: {m['recipe']}" for m in meals))
    if not lines:
        return []  # nothing on record worth a notice
    if ready.status in ("caution", "rest_suggested") and any(e.kind == "workout" for e in events):
        lines.append("You have a workout planned; your data suggests going easier or moving it.")
    return [
        Notice(
            "morning_briefing",
            f"morning:{ctx.today}",
            f"Today, {ctx.today:%A %d %B}",
            "\n".join(lines),
            {"date": ctx.today.isoformat(), "readiness": ready.status},
        )  # fmt: skip
    ]


def workout_reminder(ctx: Context) -> list[Notice]:
    lead = timedelta(minutes=ctx.settings.reminder_minutes)
    found = []
    for e in _events(ctx, ctx.today, ctx.today + timedelta(days=1), "workout"):
        if ctx.now < e.starts_at <= ctx.now + lead:
            minutes = round((e.starts_at - ctx.now).total_seconds() / 60)
            found.append(
                # Keyed on the start time too: a moved workout is reminded about again.
                Notice(
                    "workout_reminder",
                    f"reminder:{e.id}:{e.starts_at:%Y%m%dT%H%M}",
                    f"{e.title} at {_clock(e.starts_at, ctx.tz)}",
                    f"Starts in {minutes} minutes.",
                    {"event_id": str(e.id)},
                )  # fmt: skip
            )
    return found


def missed_workout(ctx: Context) -> list[Notice]:
    found = []
    for e in _events(ctx, ctx.today - timedelta(days=1), ctx.today, "workout"):
        if e.ends_at + MISSED_AFTER <= ctx.now:
            found.append(
                Notice(
                    "missed_workout",
                    f"missed:{e.id}:{e.starts_at:%Y%m%dT%H%M}",
                    f"No workout logged for {e.title}",
                    f"It was planned for {e.starts_at.astimezone(ctx.tz):%A %H:%M}. If you did it, "
                    "log it; otherwise move it or mark it skipped. Nothing was recorded.",
                    {"event_id": str(e.id)},
                )  # fmt: skip
            )
    return found


def weekly_review(ctx: Context) -> list[Notice]:
    # From the chosen weekday's morning until two days later, in case the app was off.
    start, _ = coaching.week_of(ctx.today)
    due = datetime.combine(start + timedelta(days=ctx.settings.weekly_review_weekday),
                           ctx.settings.morning_time, ctx.tz)  # fmt: skip
    if ctx.settings.weekly_review_weekday > 4:
        due -= timedelta(days=7)  # a weekend review day reviews the week just ending
    if not due <= ctx.local < due + timedelta(days=3):
        return []
    last_week = start - timedelta(days=7)
    key = f"review:{last_week}"
    if _exists(ctx, key):
        return []  # do not ask the model again on every run
    out = coaching.week(ctx.db, ctx.user_id, last_week)
    facts = out.facts
    empty = (
        facts["nutrition"]["days_logged"] == 0
        and facts["training"]["sessions"] == 0
        and facts["body_weight"]["readings"] == 0
        and facts["recovery"]["checkins"] == 0
    )
    if empty:
        return []
    existing = ctx.db.scalar(
        select(CoachingReview).where(
            CoachingReview.user_id == ctx.user_id, CoachingReview.week_start == last_week
        )
    )
    provider = ctx.inference if ctx.settings.weekly_review_narrative else None
    review = existing or coaching.create_review(ctx.db, ctx.user_id, provider, last_week)
    good = [f["message"] for f in review.findings if f["severity"] == "good"]
    watch = [f["message"] for f in review.findings if f["severity"] == "attention"]
    body = review.narrative or "\n".join(
        [*(f"+ {m}" for m in good), *(f"! {m}" for m in watch)] or ["No findings this week."]
    )
    return [
        Notice(
            "weekly_review",
            key,
            f"Your week of {last_week:%d %B}",
            body,
            {
                "review_id": str(review.id),
                "week_start": last_week.isoformat(),
                "written_by_model": review.narrative is not None,
            },
        )  # fmt: skip
    ]


def weigh_in_nudge(ctx: Context) -> list[Notice]:
    latest = observations.latest(ctx.db, ctx.user_id, "body_weight")
    if latest is None:
        return []  # never weighed in: not something this user tracks
    days = (ctx.today - latest.observed_at.astimezone(ctx.tz).date()).days
    if days < WEIGH_IN_DAYS:
        return []
    week_start, _ = coaching.week_of(ctx.today)
    return [
        Notice(
            "weigh_in_nudge",
            f"weighin:{week_start}",
            "No weigh-in for a while",
            f"Your last body weight was recorded {days} days ago, so your trend and any "
            "weight goal are running on old data.",
            {"days": days},
        )  # fmt: skip
    ]


def logging_gap(ctx: Context) -> list[Notice]:
    if not nutrition.list_targets(ctx.db, ctx.user_id):
        return []
    last = ctx.db.scalar(
        select(Meal.local_date).where(Meal.user_id == ctx.user_id)
        .order_by(Meal.local_date.desc()).limit(1)
    )  # fmt: skip
    if last is None:
        return []
    days = (ctx.today - last).days - 1  # whole days with nothing logged, not counting today
    if days < LOGGING_GAP_DAYS or days > 14:
        return []  # after two weeks they have stopped; do not keep nagging
    week_start, _ = coaching.week_of(ctx.today)
    return [
        Notice(
            "logging_gap",
            f"gap:{week_start}",
            "No meals logged recently",
            f"Nothing has been logged for {days} days. Those days count as unknown, not as "
            "zero, so your averages rest on fewer days.",
            {"days": days},
        )  # fmt: skip
    ]


def actions_expiring(ctx: Context) -> list[Notice]:
    soon = list(
        ctx.db.scalars(
            select(ProposedAction).where(
                ProposedAction.user_id == ctx.user_id,
                ProposedAction.status == "proposed",
                ProposedAction.expires_at > ctx.now,
                ProposedAction.expires_at <= ctx.now + timedelta(hours=24),
            )
        )
    )
    return [
        Notice(
            "actions_expiring",
            f"expiring:{a.id}",
            "A proposal is about to expire",
            f'"{a.summary}" is waiting for your decision and expires at '
            f"{a.expires_at.astimezone(ctx.tz):%A %H:%M}.",
            {"action_id": str(a.id)},
        )  # fmt: skip
        for a in soon
    ]


def meal_plan_ending(ctx: Context) -> list[Notice]:
    plans = [p for p in meal_planning.list_plans(ctx.db, ctx.user_id, "active")]
    current = [p for p in plans if p.start_date <= ctx.today <= p.end_date]
    if not current:
        return []
    last: MealPlan = max(current, key=lambda p: p.end_date)
    later = any(p.end_date > last.end_date for p in plans)
    days_left = (last.end_date - ctx.today).days
    if later or days_left > 1:
        return []
    when = "today" if days_left == 0 else "tomorrow"
    return [
        Notice(
            "meal_plan_ending",
            f"plan_end:{last.id}",
            f"Your meal plan ends {when}",
            f'"{last.name}" runs until {last.end_date:%A %d %B} and nothing is planned after it.',
            {"plan_id": str(last.id)},
        )  # fmt: skip
    ]


def _exists(ctx: Context, key: str) -> bool:
    from fitness.proactive.models import Notification

    return (
        ctx.db.scalar(
            select(Notification.id).where(
                Notification.user_id == ctx.user_id, Notification.dedupe_key == key
            )
        )
        is not None
    )


CHECKS = {
    "morning_briefing": morning_briefing,
    "workout_reminder": workout_reminder,
    "missed_workout": missed_workout,
    "weekly_review": weekly_review,
    "weigh_in_nudge": weigh_in_nudge,
    "logging_gap": logging_gap,
    "actions_expiring": actions_expiring,
    "meal_plan_ending": meal_plan_ending,
}
