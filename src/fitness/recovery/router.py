import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from fitness.errors import DomainError, NotFoundError
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.profiles import service as profiles
from fitness.recovery import service
from fitness.recovery.schemas import CheckinIn, CheckinOut, Readiness, TrainingLoad

router = APIRouter(prefix="/v1/recovery", tags=["recovery"])

User = Depends(get_current_user_id)
Db = Depends(get_session)


def _not_future(db: Session, user_id: uuid.UUID, day: date) -> None:
    if day > profiles.today(db, user_id):
        raise DomainError("that day has not happened yet")


@router.put("/checkins/{day}", response_model=CheckinOut)
def save_checkin(day: date, data: CheckinIn, user_id: uuid.UUID = User, db: Session = Db):
    """Say how you feel on a day (ratings 1 to 5, a note) and, if you know them, last
    night's sleep and this morning's resting heart rate or HRV. Sending again amends
    the day: only the fields you send change."""
    _not_future(db, user_id, day)
    if not data.model_fields_set:
        raise DomainError("send at least one field")
    service.save_checkin(db, user_id, day, data)
    db.commit()
    found = service.checkin_out(db, user_id, day)
    if found is None:  # every field sent was null: the day is now empty
        raise NotFoundError("no check-in for that day")
    return found


@router.get("/checkins", response_model=list[CheckinOut])
def list_checkins(
    start: date | None = None,
    end: date | None = None,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    end = end or profiles.today(db, user_id)
    start = start or end - timedelta(days=13)
    if end < start or (end - start).days > 92:
        raise DomainError("ask for between 1 and 93 days")
    return service.list_checkins(db, user_id, start, end)


@router.get("/checkins/{day}", response_model=CheckinOut)
def get_checkin(day: date, user_id: uuid.UUID = User, db: Session = Db):
    found = service.checkin_out(db, user_id, day)
    if found is None:
        raise NotFoundError("no check-in for that day")
    return found


@router.delete("/checkins/{day}", status_code=204)
def delete_checkin(day: date, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_checkin(db, user_id, day)
    db.commit()
    return Response(status_code=204)


@router.get("/readiness", response_model=Readiness)
def readiness(day: date | None = Query(default=None, alias="date"), user_id: uuid.UUID = User,
              db: Session = Db):  # fmt: skip
    """What your own data says about training today: sleep, heart readings and how you
    feel against your recent normal, and how hard the last week was. Rule-based, with
    the numbers behind every signal. Not a medical assessment."""
    day = day or profiles.today(db, user_id)
    _not_future(db, user_id, day)
    return service.readiness(db, user_id, day)


@router.get("/load", response_model=TrainingLoad)
def training_load(
    end: date | None = None,
    weeks: int = Query(default=8, ge=1, le=26),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """Training week by week, the last 7 days against the 4 weeks before, and each
    muscle group's recent work."""
    return service.training_load(db, user_id, end or profiles.today(db, user_id), weeks)
