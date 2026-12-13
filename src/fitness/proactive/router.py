import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.integrations.inference.provider import InferenceProvider
from fitness.integrations.inference.registry import get_inference_provider
from fitness.proactive import service
from fitness.proactive.schemas import NotificationOut, RunResult, Settings

router = APIRouter(tags=["notifications"])

User = Depends(get_current_user_id)
Db = Depends(get_session)


@router.get("/v1/notifications", response_model=list[NotificationOut])
def list_notifications(
    unread: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """What the app noticed on its own, newest first. Notices never change your data."""
    return service.list_notifications(db, user_id, unread, limit)


@router.post("/v1/notifications/read-all")
def read_all(user_id: uuid.UUID = User, db: Session = Db):
    count = service.mark_all_read(db, user_id)
    db.commit()
    return {"marked_read": count}


@router.post("/v1/notifications/{notification_id}/read", response_model=NotificationOut)
def read(notification_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    found = service.mark_read(db, user_id, notification_id)
    db.commit()
    return found


@router.delete("/v1/notifications/{notification_id}", status_code=204)
def delete(notification_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete(db, user_id, notification_id)
    db.commit()
    return Response(status_code=204)


@router.get("/v1/proactive/settings", response_model=Settings)
def get_settings(user_id: uuid.UUID = User, db: Session = Db):
    return service.get_settings(db, user_id)


@router.put("/v1/proactive/settings", response_model=Settings)
def put_settings(data: Settings, user_id: uuid.UUID = User, db: Session = Db):
    """Turn everything off (`enabled: false`), turn single kinds off, or change times."""
    saved = service.put_settings(db, user_id, data)
    db.commit()
    return saved


@router.post("/v1/proactive/run", response_model=RunResult)
def run_now(
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Depends(get_inference_provider),
):
    """Run your checks now instead of waiting for the schedule. Returns only notices
    that are new; running again creates nothing twice."""
    created = service.run_user(db, user_id, provider)
    db.commit()
    return RunResult(created=created)
