import uuid
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from fitness.errors import DomainError, NotFoundError
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.integrations.food_data.provider import FoodDataProvider
from fitness.integrations.food_data.registry import get_food_data_providers, resolve
from fitness.nutrition import analytics, drafts, service
from fitness.nutrition.schemas import (
    DayDetail,
    DayMark,
    DayMealOut,
    DayOut,
    FoodCandidateOut,
    FoodCreate,
    FoodImport,
    FoodOut,
    MealIn,
    MealOut,
    NutritionSummary,
    TargetIn,
    TargetOut,
)

router = APIRouter(prefix="/v1/nutrition", tags=["nutrition"])

MAX_RANGE_DAYS = 366


def _range(start: date, end: date) -> None:
    if end < start:
        raise DomainError("end must not be before start")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise DomainError(f"range may span at most {MAX_RANGE_DAYS} days")


# --- foods ---------------------------------------------------------------------------


@router.get("/foods", response_model=list[FoodOut])
def search_foods(
    q: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    """Search the user's own catalog."""
    return service.search_foods(db, user_id, q, limit)


@router.post("/foods", response_model=FoodOut, status_code=201)
def create_food(
    data: FoodCreate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    food = service.create_food(db, user_id, data)
    db.commit()
    return food


@router.get("/foods/external", response_model=list[FoodCandidateOut])
def search_external_foods(
    q: str = Query(min_length=2, max_length=100),
    provider: str = "usda_fdc",
    limit: int = Query(default=10, ge=1, le=25),
    user_id: uuid.UUID = Depends(get_current_user_id),
    providers: dict[str, FoodDataProvider] = Depends(get_food_data_providers),
):
    """Search an external food database. Results are not saved until imported."""
    return [FoodCandidateOut(**vars(c)) for c in resolve(providers, provider).search(q, limit)]


@router.post("/foods/import", response_model=FoodOut, status_code=201)
def import_food(
    data: FoodImport,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
    providers: dict[str, FoodDataProvider] = Depends(get_food_data_providers),
):
    candidate = resolve(providers, data.provider).get(data.external_id)
    if candidate is None:
        raise NotFoundError("food not found at provider")
    food = service.import_food(db, user_id, candidate)
    db.commit()
    return food


@router.delete("/foods/{food_id}", status_code=204)
def delete_food(
    food_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    service.delete_food(db, user_id, food_id)
    db.commit()


# --- meals ---------------------------------------------------------------------------


@router.post("/meals", response_model=MealOut, status_code=201)
def log_meal(
    data: MealIn,
    response: Response,
    idempotency_key: str | None = Header(default=None, max_length=200),
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    """Log a meal. Retrying with the same Idempotency-Key returns the original (200)."""
    meal, created = service.log_meal(db, user_id, data, idempotency_key)
    db.commit()
    if not created:
        response.status_code = 200
    return service.meal_out(meal)


@router.get("/meals", response_model=list[MealOut])
def list_meals(
    start: date | None = None,
    end: date | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    """Meals by the user's local calendar day; defaults to today."""
    end = end or start or service.today(db, user_id)
    start = start or end
    _range(start, end)
    return [service.meal_out(m) for m in service.list_meals(db, user_id, start, end)]


@router.get("/meals/{meal_id}", response_model=MealOut)
def get_meal(
    meal_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    return service.meal_out(service.get_meal(db, user_id, meal_id))


@router.put("/meals/{meal_id}", response_model=MealOut)
def replace_meal(
    meal_id: uuid.UUID,
    data: MealIn,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    meal = service.replace_meal(db, user_id, meal_id, data)
    db.commit()
    return service.meal_out(meal)


@router.delete("/meals/{meal_id}", status_code=204)
def delete_meal(
    meal_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    service.delete_meal(db, user_id, meal_id)
    db.commit()


# --- targets --------------------------------------------------------------------------


@router.put("/targets", response_model=TargetOut)
def set_target(
    data: TargetIn,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    target = service.set_target(db, user_id, data)
    db.commit()
    return target


@router.get("/targets", response_model=list[TargetOut])
def list_targets(
    user_id: uuid.UUID = Depends(get_current_user_id), db: Session = Depends(get_session)
):
    """Every target version, oldest first."""
    return service.list_targets(db, user_id)


# --- days and analytics ---------------------------------------------------------------


@router.get("/days", response_model=list[DayOut])
def list_days(
    start: date,
    end: date,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    _range(start, end)
    return analytics.daily(db, user_id, start, end)


@router.get("/days/{day}", response_model=DayDetail)
def get_day(
    day: date,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    """Everything recorded for one day: each meal with its items, where every number
    came from, the photos it was read from, and the day's totals against its target."""
    summary = analytics.daily(db, user_id, day, day)[0]
    meals = service.list_meals(db, user_id, day, day)
    photos = drafts.photo_paths(db, user_id, [m.id for m in meals])
    return DayDetail(
        **summary.model_dump(),
        meals=[
            DayMealOut(**service.meal_out(m).model_dump(), photos=photos.get(m.id, []))
            for m in meals
        ],
    )


@router.put("/days/{day}", status_code=204)
def mark_day(
    day: date,
    data: DayMark,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    """State whether a day's log is complete (counts in averages) or partial (excluded)."""
    service.mark_day(db, user_id, day, data.completeness)
    db.commit()


@router.delete("/days/{day}", status_code=204)
def unmark_day(
    day: date,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    service.unmark_day(db, user_id, day)
    db.commit()


@router.get("/summary", response_model=NutritionSummary)
def summary(
    window_days: int = Query(default=7, ge=1, le=MAX_RANGE_DAYS),
    end: date | None = None,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    """Averages and target adherence over a window ending on `end`.

    `end` defaults to yesterday, the last full day, so a half-logged today does not
    drag the averages down.
    """
    end = end or service.today(db, user_id) - timedelta(days=1)
    return analytics.summary(db, user_id, end - timedelta(days=window_days - 1), end)
