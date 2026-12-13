import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from fitness.goals import service
from fitness.goals.schemas import GoalCreate, GoalOut, GoalStatus, GoalUpdate
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session

router = APIRouter(prefix="/v1/goals", tags=["goals"])


@router.post("", response_model=GoalOut, status_code=201)
def create_goal(
    data: GoalCreate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    goal = service.create(db, user_id, data)
    db.commit()
    return service.to_out(db, goal)


@router.get("", response_model=list[GoalOut])
def list_goals(
    status: GoalStatus | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    return [service.to_out(db, g) for g in service.list_goals(db, user_id, status=status)]


@router.get("/{goal_id}", response_model=GoalOut)
def get_goal(
    goal_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    return service.to_out(db, service.get(db, user_id, goal_id))


@router.patch("/{goal_id}", response_model=GoalOut)
def update_goal(
    goal_id: uuid.UUID,
    data: GoalUpdate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    goal = service.update(db, user_id, goal_id, data)
    db.commit()
    return service.to_out(db, goal)


@router.delete("/{goal_id}", status_code=204)
def delete_goal(
    goal_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    service.delete(db, user_id, goal_id)
    db.commit()
