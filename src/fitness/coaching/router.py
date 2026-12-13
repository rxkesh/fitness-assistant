import uuid
from datetime import date

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from fitness.coaching import service
from fitness.coaching.schemas import ReviewIn, ReviewOut, WeekOut
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.integrations.inference.provider import InferenceProvider
from fitness.integrations.inference.registry import get_inference_provider
from fitness.profiles import service as profiles

router = APIRouter(prefix="/v1/coaching", tags=["coaching"])

User = Depends(get_current_user_id)
Db = Depends(get_session)
Inference = Depends(get_inference_provider)


@router.get("/week", response_model=WeekOut)
def week(week_of: date | None = None, user_id: uuid.UUID = User, db: Session = Db):
    """A Monday-to-Sunday week computed live from your records: facts per area and the
    findings rules draw from them. No model is involved. Default: this week so far."""
    return service.week(db, user_id, week_of or profiles.today(db, user_id))


@router.post("/reviews", response_model=ReviewOut, status_code=201)
def create_review(
    data: ReviewIn | None = None,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Inference,
):
    """Store a review of a week (default: the last finished one). With a model
    available it also gets a short narrative, written only from the facts; numbers in
    it that are not in the facts are listed in `unverified_numbers`. Without one the
    review is stored with `narrative: null`. Reviewing a week again replaces it."""
    review = service.create_review(db, user_id, provider, data.week_of if data else None)
    db.commit()
    db.refresh(review)
    return review


@router.get("/reviews", response_model=list[ReviewOut])
def list_reviews(user_id: uuid.UUID = User, db: Session = Db):
    return service.list_reviews(db, user_id)


@router.get("/reviews/{review_id}", response_model=ReviewOut)
def get_review(review_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.get_review(db, user_id, review_id)


@router.delete("/reviews/{review_id}", status_code=204)
def delete_review(review_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_review(db, user_id, review_id)
    db.commit()
    return Response(status_code=204)
