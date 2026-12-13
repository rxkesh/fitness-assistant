"""Deterministic nutrition analytics.

Rules that hold everywhere in this module:
- A day with no logged meals is *missing*, not a zero-calorie day, unless the user
  explicitly marked it complete (a deliberate fast).
- A day the user marked partial never feeds an average.
- A nutrient's daily total only counts when every item that day has a value for it.
"""

import uuid
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from fitness.nutrition import service
from fitness.nutrition.models import NUTRIENTS, Meal, MealItem, NutritionDay
from fitness.nutrition.schemas import (
    Adherence,
    Coverage,
    DayOut,
    NutrientSummary,
    NutritionSummary,
    TargetOut,
    Totals,
)


def daily(db: Session, user_id: uuid.UUID, start: date, end: date) -> list[DayOut]:
    in_range = (Meal.user_id == user_id, Meal.local_date >= start, Meal.local_date <= end)
    columns = [Meal.local_date, func.count(func.distinct(Meal.id))]
    for n in NUTRIENTS:
        col = getattr(MealItem, n)
        columns += [func.sum(col), func.count().filter(col.is_(None))]
    rows = db.execute(
        select(*columns)
        .join(MealItem, MealItem.meal_id == Meal.id)
        .where(*in_range)
        .group_by(Meal.local_date)
    ).all()
    by_day = {r[0]: r for r in rows}

    marks = dict(
        db.execute(
            select(NutritionDay.local_date, NutritionDay.completeness).where(
                NutritionDay.user_id == user_id,
                NutritionDay.local_date >= start,
                NutritionDay.local_date <= end,
            )
        ).all()
    )
    targets = service.list_targets(db, user_id)

    out = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        row, mark = by_day.get(day), marks.get(day)
        totals = None
        if row is not None:
            totals = Totals()
            for i, n in enumerate(NUTRIENTS):
                total, missing = row[2 + 2 * i], row[3 + 2 * i]
                if total is not None:
                    setattr(totals, n, round(total, 2))
                if missing:
                    totals.incomplete.append(n)
        elif mark == "complete":
            totals = Totals(**dict.fromkeys(NUTRIENTS, 0.0))  # user says: nothing eaten
        target = service.target_on(targets, day)
        out.append(
            DayOut(
                date=day,
                meal_count=row[1] if row else 0,
                totals=totals,
                status=mark or ("unmarked" if row else "missing"),
                target=TargetOut.model_validate(target) if target else None,
            )
        )
    return out


def summary(db: Session, user_id: uuid.UUID, start: date, end: date) -> NutritionSummary:
    days = daily(db, user_id, start, end)
    counted = [d for d in days if d.totals is not None and d.status != "partial"]

    nutrients = {}
    for n in NUTRIENTS:
        usable = [d for d in counted if n not in d.totals.incomplete]
        values = [getattr(d.totals, n) or 0.0 for d in usable]
        ratios = [
            getattr(d.totals, n) / getattr(d.target, n)
            for d in usable
            if d.target is not None and getattr(d.target, n)
        ]
        nutrients[n] = NutrientSummary(
            average=round(sum(values) / len(values), 2) if values else None,
            days_used=len(values),
            adherence=Adherence(
                days_evaluated=len(ratios),
                mean_fraction_of_target=round(sum(ratios) / len(ratios), 4),
                days_within_10_percent=sum(1 for r in ratios if 0.9 <= r <= 1.1),
            )
            if ratios
            else None,
        )

    by_source = dict(
        db.execute(
            select(MealItem.nutrition_source, func.sum(MealItem.kcal))
            .join(Meal, MealItem.meal_id == Meal.id)
            .where(Meal.user_id == user_id, Meal.local_date >= start, Meal.local_date <= end)
            .group_by(MealItem.nutrition_source)
        ).all()
    )
    total_kcal = sum(v or 0 for v in by_source.values())

    return NutritionSummary(
        start=start,
        end=end,
        coverage=Coverage(
            days_in_window=len(days),
            days_with_meals=sum(1 for d in days if d.meal_count),
            days_marked_complete=sum(1 for d in days if d.status == "complete"),
            days_marked_partial=sum(1 for d in days if d.status == "partial"),
            days_missing=sum(1 for d in days if d.status == "missing"),
            days_counted=len(counted),
        ),
        nutrients=nutrients,
        kcal_share_by_source={
            k: round((v or 0) / total_kcal, 4) for k, v in sorted(by_source.items())
        }
        if total_kcal
        else {},
    )
