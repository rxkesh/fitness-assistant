"""Meal drafts: what a model read from a description or photos, held for review.

Nothing here counts as eaten. `confirm` is the only way a draft becomes a meal, and it
goes through the same `log_meal` as every other meal.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.config import get_settings
from fitness.errors import ConflictError, DomainError, NotFoundError
from fitness.integrations.inference.provider import InferenceProvider
from fitness.nutrition import extraction, service
from fitness.nutrition.images import NormalizedImage, shrink
from fitness.nutrition.models import NUTRIENTS, Food, Meal, MealDraft, MealDraftImage
from fitness.nutrition.schemas import (
    DraftEstimate,
    DraftImageOut,
    DraftItemOut,
    DraftUpdate,
    FoodMatch,
    MealDraftOut,
    MealIn,
    MealItemIn,
    Totals,
)
from fitness.profiles import service as profiles

# The model endpoint accepts about 2 MiB per request; base64 adds a third.
_IMAGE_BYTES_PER_REQUEST = 1_300_000
_MATCHES_SHOWN = 3


def create(
    db: Session,
    user_id: uuid.UUID,
    *,
    text: str | None,
    images: list[NormalizedImage],
    occurred_at: datetime | None = None,
    meal_type: str | None = None,
) -> MealDraft:
    if not text and not images:
        raise DomainError("give a description, at least one photo, or both")
    draft = MealDraft(
        user_id=user_id,
        status="pending",
        input_text=text or None,
        occurred_at=occurred_at or datetime.now(UTC),
        meal_type=meal_type,
        items=[],
        questions=[],
        images=[
            MealDraftImage(
                user_id=user_id,
                content_type=i.content_type,
                width=i.width,
                height=i.height,
                size_bytes=len(i.data),
                data=i.data,
            )
            for i in images
        ],
    )
    db.add(draft)
    db.flush()
    return draft


def run_extraction(
    db: Session, user_id: uuid.UUID, draft: MealDraft, provider: InferenceProvider | None
) -> None:
    """Fill the draft from its inputs. Failure is recorded on the draft, not raised: the
    description and photos are already saved, and extraction can be run again."""
    if draft.status not in ("pending", "ready", "failed"):
        raise ConflictError(f"draft is already {draft.status}")
    settings = get_settings()
    model = settings.inference_vision_model if draft.images else None
    try:
        if provider is None:
            raise DomainError("no inference endpoint is configured")
        if draft.images and not model:
            raise DomainError(
                "reading photos needs a model that can see: set FITNESS_INFERENCE_VISION_MODEL"
            )
        budget = _IMAGE_BYTES_PER_REQUEST // max(len(draft.images), 1)
        images = [("image/jpeg", shrink(i.data, budget)) for i in draft.images]
        meal, turn = extraction.extract(
            provider, draft.input_text, images, model, _about_person(db, user_id)
        )
        if not meal.items:
            raise DomainError("no food or drink was found in what you sent")
    except DomainError as e:  # includes the provider being unreachable
        draft.status, draft.error = "failed", e.message
        db.flush()
        return

    has_photos = bool(draft.images)
    draft.items = [_from_extracted(db, user_id, i, has_photos) for i in meal.items]
    draft.questions = meal.questions
    draft.name = draft.name or meal.name
    draft.meal_type = draft.meal_type or meal.meal_type
    draft.model = turn.model
    draft.input_tokens, draft.output_tokens = turn.input_tokens, turn.output_tokens
    draft.status, draft.error = "ready", None
    db.flush()


# Preference kinds that help a model estimate what this particular person ate.
_FOOD_KINDS = ("food_context", "food_preference", "dietary_restriction")
_MAX_NOTES = 40


def _about_person(db: Session, user_id: uuid.UUID) -> list[str]:
    preferences = profiles.list_preferences(db, user_id)
    return [p.value for p in preferences if p.kind in _FOOD_KINDS][:_MAX_NOTES]


def _from_extracted(
    db: Session, user_id: uuid.UUID, item: extraction.ExtractedItem, has_photos: bool
) -> dict:
    nutrients = {n: getattr(item, n) for n in NUTRIENTS}
    matches = _matches(db, user_id, item.search_term, limit=2)
    return {
        "id": uuid.uuid4().hex[:12],
        "name": item.name,
        "search_term": item.search_term,
        "quantity_g": item.quantity_g,
        # Exactly one catalog food fits: prefer its measured numbers to the estimate.
        # The user sees which food was picked and can undo it.
        "food_id": str(matches[0].id) if len(matches) == 1 else None,
        **nutrients,
        "portion_confidence": item.portion_confidence,
        "assumptions": item.assumptions,
        "estimate": {"quantity_g": item.quantity_g, **nutrients},
        # A label can only have been read if there was a photo to read it from.
        "from_label": item.from_label and has_photos,
    }


def _matches(db: Session, user_id: uuid.UUID, term: str | None, limit: int) -> list[Food]:
    if not term or not term.strip():
        return []
    return service.search_foods(db, user_id, term, limit=limit)


# --- reading --------------------------------------------------------------------------


def get(db: Session, user_id: uuid.UUID, draft_id: uuid.UUID, *, lock: bool = False) -> MealDraft:
    stmt = select(MealDraft).where(MealDraft.id == draft_id, MealDraft.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    draft = db.scalar(stmt)
    if draft is None:
        raise NotFoundError("meal draft not found")
    return draft


def list_drafts(
    db: Session, user_id: uuid.UUID, status: str | None = None, limit: int = 50
) -> list[MealDraft]:
    stmt = select(MealDraft).where(MealDraft.user_id == user_id)
    if status:
        stmt = stmt.where(MealDraft.status == status)
    return list(db.scalars(stmt.order_by(MealDraft.id.desc()).limit(limit)))


def image(db: Session, user_id: uuid.UUID, draft_id: uuid.UUID, image_id: uuid.UUID):
    found = db.scalar(
        select(MealDraftImage).where(
            MealDraftImage.id == image_id,
            MealDraftImage.draft_id == draft_id,
            MealDraftImage.user_id == user_id,
        )
    )
    if found is None:
        raise NotFoundError("image not found")
    return found


def photo_paths(
    db: Session, user_id: uuid.UUID, meal_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    """For meals that were confirmed from a photo draft: where to fetch the photos."""
    if not meal_ids:
        return {}
    rows = db.execute(
        select(MealDraft.meal_id, MealDraft.id, MealDraftImage.id)
        .join(MealDraftImage, MealDraftImage.draft_id == MealDraft.id)
        .where(MealDraft.user_id == user_id, MealDraft.meal_id.in_(meal_ids))
        .order_by(MealDraftImage.id)
    ).all()
    paths: dict[uuid.UUID, list[str]] = {}
    root = get_settings().root_path
    for meal_id, draft_id, image_id in rows:
        path = f"{root}/v1/nutrition/meal-drafts/{draft_id}/images/{image_id}"
        paths.setdefault(meal_id, []).append(path)
    return paths


def _resolve(db: Session, user_id: uuid.UUID, item: dict) -> DraftItemOut:
    """The item as it would be logged right now."""
    estimate = item.get("estimate")
    food = None
    if item.get("food_id"):
        food = db.scalar(
            select(Food).where(Food.id == uuid.UUID(item["food_id"]), Food.user_id == user_id)
        )
    if food is not None:
        grams = item["quantity_g"]
        nutrients = {
            n: None if getattr(food, n) is None else round(getattr(food, n) * grams / 100, 2)
            for n in NUTRIENTS
        }
        source, checks = ("user_entered" if food.source == "user" else "food_database"), []
    else:
        nutrients = {n: item.get(n) for n in NUTRIENTS}
        unchanged = estimate is not None and all(nutrients[n] == estimate.get(n) for n in NUTRIENTS)
        read = "nutrition_label" if item.get("from_label") else "ai_estimated"
        source = read if unchanged else "user_entered"
        checks = extraction.flags(item.get("quantity_g"), nutrients) if unchanged else []
    return DraftItemOut(
        id=item["id"],
        name=food.name if food else item["name"],
        quantity_g=item.get("quantity_g"),
        food_id=food.id if food else None,
        nutrition_source=source,
        portion_confidence=item.get("portion_confidence"),
        assumptions=item.get("assumptions"),
        estimate=DraftEstimate(**estimate) if estimate else None,
        flags=checks,
        matches=[
            FoodMatch(food_id=f.id, name=f.name, brand=f.brand, kcal_per_100g=f.kcal)
            for f in _matches(db, user_id, item.get("search_term"), _MATCHES_SHOWN)
        ],
        **nutrients,
    )


def out(db: Session, user_id: uuid.UUID, draft: MealDraft) -> MealDraftOut:
    items = [_resolve(db, user_id, i) for i in draft.items]
    return MealDraftOut(
        id=draft.id,
        status=draft.status,
        created_at=draft.created_at,
        input_text=draft.input_text,
        images=[DraftImageOut.model_validate(i) for i in draft.images],
        occurred_at=draft.occurred_at,
        meal_type=draft.meal_type,
        name=draft.name,
        notes=draft.notes,
        items=items,
        totals=_totals(items),
        questions=draft.questions,
        error=draft.error,
        model=draft.model,
        meal_id=draft.meal_id,
    )


def _totals(items: list[DraftItemOut]) -> Totals:
    totals = Totals()
    for n in NUTRIENTS:
        known = [getattr(i, n) for i in items if getattr(i, n) is not None]
        if known:
            setattr(totals, n, round(sum(known), 2))
        if len(known) < len(items):
            totals.incomplete.append(n)
    return totals


# --- changing -------------------------------------------------------------------------


def update(db: Session, user_id: uuid.UUID, draft_id: uuid.UUID, data: DraftUpdate) -> MealDraft:
    draft = get(db, user_id, draft_id, lock=True)
    if draft.status not in ("ready", "failed"):
        raise ConflictError(f"draft is already {draft.status}")
    sent = data.model_fields_set
    for field in ("meal_type", "name", "notes"):
        if field in sent:
            setattr(draft, field, getattr(data, field))
    if "occurred_at" in sent and data.occurred_at is not None:
        draft.occurred_at = data.occurred_at
    if "items" in sent and data.items is not None:
        previous = {i["id"]: i for i in draft.items}
        items = []
        for edit in data.items:
            old = previous.get(edit.id) if edit.id else None
            if edit.id and old is None:
                raise DomainError(f"this draft has no item '{edit.id}'")
            if edit.food_id is not None:
                service.get_food(db, user_id, edit.food_id)  # must be the user's own
            items.append(
                {
                    "id": edit.id or uuid.uuid4().hex[:12],
                    "name": edit.name or (old or {}).get("name"),
                    "search_term": (old or {}).get("search_term"),
                    "quantity_g": edit.quantity_g,
                    "food_id": str(edit.food_id) if edit.food_id else None,
                    **{n: getattr(edit, n) for n in NUTRIENTS},
                    "portion_confidence": edit.portion_confidence,
                    "assumptions": (old or {}).get("assumptions"),
                    "estimate": (old or {}).get("estimate"),
                    "from_label": (old or {}).get("from_label", False),
                }
            )
        draft.items = items
        # A failed draft the user filled in by hand is as reviewable as any other.
        draft.status, draft.error = "ready", None
    db.flush()
    return draft


def confirm(db: Session, user_id: uuid.UUID, draft_id: uuid.UUID) -> Meal:
    """The user has reviewed the draft: log it. Confirming twice returns the same meal."""
    draft = get(db, user_id, draft_id, lock=True)
    if draft.status == "confirmed" and draft.meal_id is not None:
        return service.get_meal(db, user_id, draft.meal_id)
    if draft.status != "ready":
        raise ConflictError(f"draft is {draft.status}, not ready to confirm")

    read_by = "image_estimation" if draft.images else "text_extraction"
    items = []
    for raw in draft.items:
        item = _resolve(db, user_id, raw)
        method = "label_scan" if raw.get("from_label") else read_by
        common = dict(
            quantity_g=item.quantity_g,
            identification_method=method if item.estimate else "manual",
            portion_confidence=item.portion_confidence,
            user_confirmed=True,  # this call is the user's confirmation
        )
        if item.food_id is not None:
            items.append(MealItemIn(food_id=item.food_id, **common))
        else:
            nutrients = {n: getattr(item, n) for n in NUTRIENTS}
            items.append(
                MealItemIn(
                    name=item.name, nutrition_source=item.nutrition_source, **nutrients, **common
                )
            )
    data = MealIn(
        occurred_at=draft.occurred_at,
        meal_type=draft.meal_type,
        name=draft.name,
        notes=draft.notes,
        items=items,
    )
    meal, _ = service.log_meal(db, user_id, data, idempotency_key=f"draft:{draft.id}")
    draft.status, draft.meal_id = "confirmed", meal.id
    db.flush()
    return meal


def discard(db: Session, user_id: uuid.UUID, draft_id: uuid.UUID) -> None:
    draft = get(db, user_id, draft_id, lock=True)
    if draft.status == "confirmed":
        raise ConflictError("draft is already confirmed; delete the meal instead")
    draft.status = "discarded"
    draft.images = []  # a discarded draft keeps no photos
    db.flush()
