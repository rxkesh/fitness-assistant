import uuid
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from fitness.errors import DomainError, NotFoundError
from fitness.integrations.food_data.provider import FoodCandidate
from fitness.nutrition.models import (
    NUTRIENTS,
    Food,
    Meal,
    MealItem,
    NutritionDay,
    NutritionTarget,
)
from fitness.nutrition.schemas import (
    FoodCreate,
    MealIn,
    MealItemIn,
    MealItemOut,
    MealOut,
    TargetIn,
    Totals,
)
from fitness.profiles.service import today, user_timezone
from fitness.search import name_matches

# --- foods ---------------------------------------------------------------------------


def create_food(db: Session, user_id: uuid.UUID, data: FoodCreate) -> Food:
    food = Food(user_id=user_id, source="user", **data.model_dump())
    db.add(food)
    db.flush()
    return food


def import_food(db: Session, user_id: uuid.UUID, candidate: FoodCandidate) -> Food:
    """Copy a provider food into the user's catalog. Importing twice returns the same row."""
    existing = db.scalar(
        select(Food).where(
            Food.user_id == user_id,
            Food.source == candidate.provider,
            Food.external_id == candidate.external_id,
        )
    )
    if existing is not None:
        return existing
    food = Food(
        user_id=user_id,
        source=candidate.provider,
        external_id=candidate.external_id,
        name=candidate.name,
        brand=candidate.brand,
        servings=candidate.servings,
        **{n: getattr(candidate, n) for n in NUTRIENTS},
    )
    db.add(food)
    db.flush()
    return food


def get_food(db: Session, user_id: uuid.UUID, food_id: uuid.UUID) -> Food:
    food = db.scalar(select(Food).where(Food.id == food_id, Food.user_id == user_id))
    if food is None:
        raise NotFoundError("food not found")
    return food


def search_foods(db: Session, user_id: uuid.UUID, q: str | None, limit: int = 25) -> list[Food]:
    stmt = select(Food).where(Food.user_id == user_id)
    stmt = stmt.where(name_matches(Food.name, q))
    return list(db.scalars(stmt.order_by(Food.name).limit(limit)))


def delete_food(db: Session, user_id: uuid.UUID, food_id: uuid.UUID) -> None:
    # Logged meal items keep their snapshot; only their link to the catalog is cleared.
    db.delete(get_food(db, user_id, food_id))
    db.flush()


# --- meals ---------------------------------------------------------------------------


def _build_item(db: Session, user_id: uuid.UUID, data: MealItemIn) -> MealItem:
    common = dict(
        user_id=user_id,
        identification_method=data.identification_method,
        portion_confidence=data.portion_confidence,
        user_confirmed=data.user_confirmed,
    )
    if data.food_id is None:
        return MealItem(
            name=data.name,
            quantity_g=data.quantity_g,
            nutrition_source=data.nutrition_source or "user_entered",
            **{n: getattr(data, n) for n in NUTRIENTS},
            **common,
        )

    food = get_food(db, user_id, data.food_id)
    if data.quantity_g is not None:
        grams = data.quantity_g
    else:
        serving = next((s for s in food.servings if s["label"] == data.serving_label), None)
        if serving is None:
            raise DomainError(f"food '{food.name}' has no serving '{data.serving_label}'")
        grams = serving["grams"] * data.serving_count

    def scaled(per_100g: float | None) -> float | None:
        return None if per_100g is None else round(per_100g * grams / 100, 2)

    return MealItem(
        food_id=food.id,
        name=food.name,
        quantity_g=grams,
        nutrition_source="user_entered" if food.source == "user" else "food_database",
        **{n: scaled(getattr(food, n)) for n in NUTRIENTS},
        **common,
    )


def _apply(db: Session, user_id: uuid.UUID, meal: Meal, data: MealIn) -> None:
    meal.occurred_at = data.occurred_at or meal.occurred_at or datetime.now(UTC)
    meal.local_date = meal.occurred_at.astimezone(user_timezone(db, user_id)).date()
    meal.meal_type = data.meal_type
    meal.name = data.name
    meal.notes = data.notes
    meal.items = [_build_item(db, user_id, item) for item in data.items]


def log_meal(
    db: Session, user_id: uuid.UUID, data: MealIn, idempotency_key: str | None = None
) -> tuple[Meal, bool]:
    """Returns (meal, created). A repeated idempotency key returns the original meal."""

    def existing() -> Meal | None:
        return db.scalar(
            select(Meal).where(Meal.user_id == user_id, Meal.idempotency_key == idempotency_key)
        )

    if idempotency_key is not None and (meal := existing()) is not None:
        return meal, False
    meal = Meal(user_id=user_id, idempotency_key=idempotency_key)
    _apply(db, user_id, meal, data)
    db.add(meal)
    try:
        db.flush()
    except IntegrityError:
        # A concurrent request with the same key won the race; return its meal.
        db.rollback()
        if idempotency_key is None or (meal := existing()) is None:
            raise
        return meal, False
    return meal, True


def get_meal(db: Session, user_id: uuid.UUID, meal_id: uuid.UUID) -> Meal:
    meal = db.scalar(select(Meal).where(Meal.id == meal_id, Meal.user_id == user_id))
    if meal is None:
        raise NotFoundError("meal not found")
    return meal


def replace_meal(db: Session, user_id: uuid.UUID, meal_id: uuid.UUID, data: MealIn) -> Meal:
    meal = get_meal(db, user_id, meal_id)
    _apply(db, user_id, meal, data)
    db.flush()
    return meal


def delete_meal(db: Session, user_id: uuid.UUID, meal_id: uuid.UUID) -> None:
    db.delete(get_meal(db, user_id, meal_id))
    db.flush()


def list_meals(db: Session, user_id: uuid.UUID, start: date, end: date) -> list[Meal]:
    return list(
        db.scalars(
            select(Meal)
            .where(Meal.user_id == user_id, Meal.local_date >= start, Meal.local_date <= end)
            .order_by(Meal.occurred_at)
        )
    )


def totals(items: list[MealItem]) -> Totals:
    out = Totals()
    for n in NUTRIENTS:
        known = [getattr(i, n) for i in items if getattr(i, n) is not None]
        if known:
            setattr(out, n, round(sum(known), 2))
        if len(known) < len(items):
            out.incomplete.append(n)
    return out


def meal_out(meal: Meal) -> MealOut:
    return MealOut(
        id=meal.id,
        occurred_at=meal.occurred_at,
        local_date=meal.local_date,
        logged_at=meal.created_at,
        meal_type=meal.meal_type,
        name=meal.name,
        notes=meal.notes,
        items=[MealItemOut.model_validate(i) for i in meal.items],
        totals=totals(meal.items),
    )


# --- targets and day marks ------------------------------------------------------------


def set_target(db: Session, user_id: uuid.UUID, data: TargetIn) -> NutritionTarget:
    """Starts a new target version; setting the same effective_from again amends it."""
    effective_from = data.effective_from or today(db, user_id)
    values = {n: getattr(data, n) for n in NUTRIENTS}
    db.execute(
        insert(NutritionTarget)
        .values(id=uuid.uuid7(), user_id=user_id, effective_from=effective_from, **values)
        .on_conflict_do_update(
            index_elements=["user_id", "effective_from"],
            set_={**values, "updated_at": datetime.now(UTC)},
        )
    )
    return db.scalar(
        select(NutritionTarget)
        .where(NutritionTarget.user_id == user_id, NutritionTarget.effective_from == effective_from)
        .execution_options(populate_existing=True)
    )


def list_targets(db: Session, user_id: uuid.UUID) -> list[NutritionTarget]:
    """All target versions, oldest first."""
    return list(
        db.scalars(
            select(NutritionTarget)
            .where(NutritionTarget.user_id == user_id)
            .order_by(NutritionTarget.effective_from)
        )
    )


def target_on(targets: list[NutritionTarget], day: date) -> NutritionTarget | None:
    current = None
    for t in targets:  # ascending
        if t.effective_from > day:
            break
        current = t
    return current


def mark_day(db: Session, user_id: uuid.UUID, day: date, completeness: str) -> None:
    db.execute(
        insert(NutritionDay)
        .values(user_id=user_id, local_date=day, completeness=completeness)
        .on_conflict_do_update(
            index_elements=["user_id", "local_date"],
            set_={"completeness": completeness, "updated_at": datetime.now(UTC)},
        )
    )


def unmark_day(db: Session, user_id: uuid.UUID, day: date) -> None:
    row = db.get(NutritionDay, (user_id, day))
    if row is not None:
        db.delete(row)
        db.flush()
