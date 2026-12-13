import uuid
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from fitness.errors import NotFoundError
from fitness.profiles.models import UserPreference, UserProfile
from fitness.profiles.schemas import PreferenceCreate, PreferenceUpdate, ProfileUpdate


def get_profile(db: Session, user_id: uuid.UUID) -> UserProfile:
    profile = db.get(UserProfile, user_id)
    if profile is None:
        db.execute(insert(UserProfile).values(user_id=user_id).on_conflict_do_nothing())
        profile = db.get(UserProfile, user_id)
    return profile


def update_profile(db: Session, user_id: uuid.UUID, data: ProfileUpdate) -> UserProfile:
    profile = get_profile(db, user_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None and field in ("timezone", "unit_system"):
            continue  # non-nullable; explicit null means "leave as is"
        setattr(profile, field, value)
    db.flush()
    return profile


def user_timezone(db: Session, user_id: uuid.UUID) -> ZoneInfo:
    return ZoneInfo(get_profile(db, user_id).timezone)


def today(db: Session, user_id: uuid.UUID) -> date:
    """Today's date on the user's calendar."""
    return datetime.now(user_timezone(db, user_id)).date()


def list_preferences(
    db: Session, user_id: uuid.UUID, *, kind: str | None = None, status: str | None = "active"
) -> list[UserPreference]:
    q = select(UserPreference).where(UserPreference.user_id == user_id)
    if kind:
        q = q.where(UserPreference.kind == kind)
    if status:
        q = q.where(UserPreference.status == status)
    return list(db.scalars(q.order_by(UserPreference.created_at)))


def create_preference(db: Session, user_id: uuid.UUID, data: PreferenceCreate) -> UserPreference:
    pref = UserPreference(user_id=user_id, **data.model_dump())
    if data.source == "user_statement":
        pref.last_confirmed_at = datetime.now(UTC)
    db.add(pref)
    db.flush()
    return pref


def _get_preference(db: Session, user_id: uuid.UUID, pref_id: uuid.UUID) -> UserPreference:
    pref = db.scalar(
        select(UserPreference).where(
            UserPreference.id == pref_id, UserPreference.user_id == user_id
        )
    )
    if pref is None:
        raise NotFoundError("preference not found")
    return pref


def update_preference(
    db: Session, user_id: uuid.UUID, pref_id: uuid.UUID, data: PreferenceUpdate
) -> UserPreference:
    pref = _get_preference(db, user_id, pref_id)
    if data.value is not None:
        pref.value = data.value
    if data.status is not None:
        pref.status = data.status
    if data.confirm:
        pref.source = "user_statement"
        pref.last_confirmed_at = datetime.now(UTC)
    db.flush()
    return pref


def delete_preference(db: Session, user_id: uuid.UUID, pref_id: uuid.UUID) -> None:
    db.delete(_get_preference(db, user_id, pref_id))
    db.flush()
