"""Assembles what the agent knows about the user before it says anything.

This is the small, always-relevant slice: profile, constraints, goals and current
state, all computed by the same deterministic services the API uses. History and detail
stay behind tools, fetched only when a question needs them.
"""

import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from fitness.agent.tools.base import dump
from fitness.goals import service as goals
from fitness.meal_planning import service as meal_planning
from fitness.nutrition import analytics as nutrition_analytics
from fitness.observations import service as observations
from fitness.observations.router import to_out
from fitness.profiles import service as profiles
from fitness.profiles.schemas import ProfileOut
from fitness.recovery import service as recovery
from fitness.scheduling import service as scheduling
from fitness.training import analytics as training_analytics
from fitness.training import service as training


def build(db: Session, user_id: uuid.UUID) -> dict:
    profile = profiles.get_profile(db, user_id)
    tz = profiles.user_timezone(db, user_id)
    now = datetime.now(tz)
    today = now.date()
    yesterday = today - timedelta(days=1)
    program = training.active_program(db, user_id)
    weight = observations.latest(db, user_id, "body_weight")

    training_week = training_analytics.summary(db, user_id, today - timedelta(days=6), today)
    return {
        "now": now.isoformat(timespec="minutes"),
        "weekday": now.strftime("%A"),
        "profile": dump(ProfileOut.model_validate(profile)),
        # Active statements about the user. "inferred" ones are unconfirmed guesses.
        "preferences": [
            {"kind": p.kind, "value": p.value, "source": p.source}
            for p in profiles.list_preferences(db, user_id)
        ],
        "active_goals": [
            dump(goals.to_out(db, g)) for g in goals.list_goals(db, user_id, status="active")
        ],
        "latest_body_weight": dump(to_out(weight)) if weight else None,
        "nutrition": {
            "today_so_far": dump(nutrition_analytics.daily(db, user_id, today, today)[0]),
            "last_7_full_days": dump(
                nutrition_analytics.summary(db, user_id, yesterday - timedelta(days=6), yesterday)
            ),
        },
        # Rule-based, from the user's own records. Details: get_readiness.
        "readiness_today": _readiness(db, user_id, today),
        # From the active meal plan. Intentions: "eaten" is true only once logged.
        "meals_planned_today": meal_planning.planned_brief(db, user_id, today),
        # Plans, not records. "missed" means its time passed and nothing was logged.
        "schedule_next_7_days": [
            dump(scheduling.to_out(e))
            for e in scheduling.list_events(db, user_id, today, today + timedelta(days=7))
            if e.status != "cancelled"
        ],
        "training": {
            "last_7_days": training_week.model_dump(
                mode="json", exclude={"plan_adherence": {"exercises"}}
            ),
            "active_program": program.name if program else None,
            "next_workout": dump(training.next_workout(db, program)) if program else None,
        },
    }


def _readiness(db: Session, user_id: uuid.UUID, today) -> dict:
    found = recovery.readiness(db, user_id, today)
    return {
        "status": found.status,
        "signals": [s.message for s in found.signals],
        "missing": found.missing,
    }
