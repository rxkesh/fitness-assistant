import uuid

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import AwareDatetime, TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from fitness.errors import DomainError
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.integrations.inference.provider import InferenceProvider
from fitness.integrations.inference.registry import get_inference_provider
from fitness.nutrition import drafts, service
from fitness.nutrition.images import MAX_IMAGES, MAX_UPLOAD_BYTES, normalize
from fitness.nutrition.schemas import DraftStatus, DraftUpdate, MealDraftOut, MealOut, MealType

router = APIRouter(prefix="/v1/nutrition/meal-drafts", tags=["meal drafts"])

User = Depends(get_current_user_id)
Db = Depends(get_session)
Inference = Depends(get_inference_provider)


def _parse(kind, value: str | None, field: str):
    if value is None or value == "":
        return None
    try:
        return TypeAdapter(kind).validate_python(value)
    except ValidationError as e:
        raise DomainError(f"{field} is not valid") from e


@router.post("", response_model=MealDraftOut, status_code=201)
def create_draft(
    text: str | None = Form(default=None, max_length=4000),
    images: list[UploadFile] = File(default=[]),
    occurred_at: str | None = Form(default=None),
    meal_type: str | None = Form(default=None),
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Inference,
):
    """Read a meal from a description, up to four photos, or both (multipart form).

    Returns a draft, never a meal. `status` is `ready` when items were extracted, or
    `failed` with `error` when they were not; either way the inputs are saved, so the
    draft can be extracted again or filled in by hand. This call waits for the model.
    """
    if len(images) > MAX_IMAGES:
        raise DomainError(f"at most {MAX_IMAGES} photos per meal")
    normalized = []
    for upload in images:
        raw = upload.file.read(MAX_UPLOAD_BYTES + 1)
        normalized.append(normalize(raw))
    draft = drafts.create(
        db,
        user_id,
        text=(text or "").strip() or None,
        images=normalized,
        occurred_at=_parse(AwareDatetime, occurred_at, "occurred_at"),
        meal_type=_parse(MealType, meal_type, "meal_type"),
    )
    db.commit()  # the inputs are kept whatever happens to the model call
    drafts.run_extraction(db, user_id, draft, provider)
    db.commit()
    return drafts.out(db, user_id, draft)


@router.get("", response_model=list[MealDraftOut])
def list_drafts(
    status: DraftStatus | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    return [drafts.out(db, user_id, d) for d in drafts.list_drafts(db, user_id, status, limit)]


@router.get("/{draft_id}", response_model=MealDraftOut)
def get_draft(draft_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return drafts.out(db, user_id, drafts.get(db, user_id, draft_id))


@router.get("/{draft_id}/images/{image_id}")
def get_draft_image(
    draft_id: uuid.UUID, image_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db
):
    image = drafts.image(db, user_id, draft_id, image_id)
    headers = {"Cache-Control": "private, max-age=86400"}
    return Response(content=image.data, media_type=image.content_type, headers=headers)


@router.patch("/{draft_id}", response_model=MealDraftOut)
def update_draft(
    draft_id: uuid.UUID, data: DraftUpdate, user_id: uuid.UUID = User, db: Session = Db
):
    """Correct the draft before confirming: change amounts or numbers, swap an item for
    a catalog food (`food_id` + `quantity_g`), remove items, or add your own."""
    draft = drafts.update(db, user_id, draft_id, data)
    db.commit()
    return drafts.out(db, user_id, draft)


@router.post("/{draft_id}/extract", response_model=MealDraftOut)
def extract_again(
    draft_id: uuid.UUID,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Inference,
):
    """Run the model again on the saved description and photos, replacing the items."""
    draft = drafts.get(db, user_id, draft_id, lock=True)
    drafts.run_extraction(db, user_id, draft, provider)
    db.commit()
    return drafts.out(db, user_id, draft)


@router.post("/{draft_id}/confirm", response_model=MealOut, status_code=201)
def confirm_draft(draft_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Log the draft as a meal. Only now does it count toward anything."""
    meal = drafts.confirm(db, user_id, draft_id)
    db.commit()
    return service.meal_out(meal)


@router.delete("/{draft_id}", status_code=204)
def discard_draft(draft_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Discard the draft and delete its photos."""
    drafts.discard(db, user_id, draft_id)
    db.commit()
