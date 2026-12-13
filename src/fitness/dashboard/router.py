import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from fitness.agent import actions
from fitness.agent.schemas import ActionOut
from fitness.goals import service as goals
from fitness.goals.schemas import GoalOut
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.meal_planning import service as meal_planning
from fitness.nutrition import analytics
from fitness.nutrition import service as nutrition
from fitness.nutrition.schemas import DayOut
from fitness.observations import service as observations
from fitness.observations.router import to_out
from fitness.observations.schemas import ObservationOut
from fitness.proactive import service as proactive
from fitness.recovery import service as recovery
from fitness.recovery.schemas import Readiness
from fitness.scheduling import service as scheduling
from fitness.scheduling.schemas import EventOut
from fitness.training import analytics as training_analytics
from fitness.training import service as training
from fitness.training.schemas import NextWorkout, TrainingSummary

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


class TrainingToday(BaseModel):
    last_7_days: TrainingSummary
    next_workout: NextWorkout | None  # from the active program, if there is one


class Dashboard(BaseModel):
    date: date
    nutrition: DayOut
    training: TrainingToday
    active_goals: list[GoalOut]
    latest_body_weight: ObservationOut | None
    schedule_today: list[EventOut]  # what is planned for today
    # Meals the active meal plan has for today; `eaten` only once logged.
    meals_planned_today: list[dict]
    readiness: Readiness  # rule-based reading of today's recovery data
    unread_notifications: int  # notices from the proactive checks; see /v1/notifications
    pending_actions: list[ActionOut]  # agent proposals waiting for a decision


@router.get("", response_model=Dashboard)
def dashboard(
    user_id: uuid.UUID = Depends(get_current_user_id), db: Session = Depends(get_session)
):
    """Today's consolidated state. Grows a section per domain as domains land."""
    today = nutrition.today(db, user_id)
    actions.expire_due(db, user_id)
    db.commit()
    weight = observations.latest(db, user_id, "body_weight")
    program = training.active_program(db, user_id)
    return Dashboard(
        date=today,
        nutrition=analytics.daily(db, user_id, today, today)[0],
        training=TrainingToday(
            last_7_days=training_analytics.summary(db, user_id, today - timedelta(days=6), today),
            next_workout=training.next_workout(db, program) if program else None,
        ),
        active_goals=[goals.to_out(db, g) for g in goals.list_goals(db, user_id, status="active")],
        latest_body_weight=to_out(weight) if weight else None,
        schedule_today=[
            scheduling.to_out(e)
            for e in scheduling.list_events(db, user_id, today, today)
            if e.status != "cancelled"
        ],
        meals_planned_today=meal_planning.planned_brief(db, user_id, today),
        readiness=recovery.readiness(db, user_id, today),
        unread_notifications=proactive.unread_count(db, user_id),
        pending_actions=actions.list_actions(db, user_id, status="proposed"),
    )
