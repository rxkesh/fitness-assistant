import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.errors import DomainError, NotFoundError
from fitness.goals.models import Goal
from fitness.goals.schemas import GoalCreate, GoalOut, GoalProgress, GoalUpdate
from fitness.observations import service as observations
from fitness.observations.metrics import METRICS


def create(db: Session, user_id: uuid.UUID, data: GoalCreate) -> Goal:
    goal = Goal(user_id=user_id, **data.model_dump())
    if data.metric_kind is not None:
        if data.metric_kind not in METRICS:
            raise DomainError(f"unknown metric kind: {data.metric_kind}")
        if data.baseline_value is None:
            latest = observations.latest(db, user_id, data.metric_kind)
            goal.baseline_value = latest.value if latest else None
    db.add(goal)
    db.flush()
    return goal


def get(db: Session, user_id: uuid.UUID, goal_id: uuid.UUID) -> Goal:
    goal = db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == user_id))
    if goal is None:
        raise NotFoundError("goal not found")
    return goal


def list_goals(db: Session, user_id: uuid.UUID, *, status: str | None = None) -> list[Goal]:
    q = select(Goal).where(Goal.user_id == user_id)
    if status:
        q = q.where(Goal.status == status)
    return list(db.scalars(q.order_by(Goal.priority, Goal.created_at)))


def update(db: Session, user_id: uuid.UUID, goal_id: uuid.UUID, data: GoalUpdate) -> Goal:
    goal = get(db, user_id, goal_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None and field in ("title", "priority", "status"):
            continue
        setattr(goal, field, value)
    db.flush()
    return goal


def delete(db: Session, user_id: uuid.UUID, goal_id: uuid.UUID) -> None:
    db.delete(get(db, user_id, goal_id))
    db.flush()


def progress(db: Session, goal: Goal) -> GoalProgress | None:
    if goal.metric_kind is None:
        return None
    latest = observations.latest(db, goal.user_id, goal.metric_kind)
    fraction = None
    if (
        latest is not None
        and goal.baseline_value is not None
        and goal.target_value is not None
        and goal.target_value != goal.baseline_value
    ):
        # Signed and unclamped: negative means moving away from the target.
        fraction = (latest.value - goal.baseline_value) / (goal.target_value - goal.baseline_value)
    return GoalProgress(
        unit=METRICS[goal.metric_kind].unit,
        current_value=latest.value if latest else None,
        current_observed_at=latest.observed_at if latest else None,
        fraction_complete=fraction,
    )


def to_out(db: Session, goal: Goal) -> GoalOut:
    out = GoalOut.model_validate(goal)
    out.progress = progress(db, goal)
    return out
