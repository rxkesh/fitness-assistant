import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.profiles import service
from fitness.profiles.schemas import (
    PreferenceCreate,
    PreferenceKind,
    PreferenceOut,
    PreferenceStatus,
    PreferenceUpdate,
    ProfileOut,
    ProfileUpdate,
)

router = APIRouter(prefix="/v1/profile", tags=["profile"])


@router.get("", response_model=ProfileOut)
def get_profile(
    user_id: uuid.UUID = Depends(get_current_user_id), db: Session = Depends(get_session)
):
    profile = service.get_profile(db, user_id)
    db.commit()
    return profile


@router.patch("", response_model=ProfileOut)
def update_profile(
    data: ProfileUpdate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    profile = service.update_profile(db, user_id, data)
    db.commit()
    return profile


@router.get("/preferences", response_model=list[PreferenceOut])
def list_preferences(
    kind: PreferenceKind | None = None,
    status: PreferenceStatus | None = "active",
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    return service.list_preferences(db, user_id, kind=kind, status=status)


@router.post("/preferences", response_model=PreferenceOut, status_code=201)
def create_preference(
    data: PreferenceCreate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    pref = service.create_preference(db, user_id, data)
    db.commit()
    return pref


@router.patch("/preferences/{pref_id}", response_model=PreferenceOut)
def update_preference(
    pref_id: uuid.UUID,
    data: PreferenceUpdate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    pref = service.update_preference(db, user_id, pref_id, data)
    db.commit()
    return pref


@router.delete("/preferences/{pref_id}", status_code=204)
def delete_preference(
    pref_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    service.delete_preference(db, user_id, pref_id)
    db.commit()
