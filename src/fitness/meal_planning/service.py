"""Recipes, meal plans and shopping lists.

Every number here is computed: a recipe's nutrition from its ingredients, a plan's
daily totals from its recipes, a shopping list from a plan. A plan is an intention;
only logging an entry as a meal records anything as eaten.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.errors import ConflictError, DomainError, NotFoundError
from fitness.meal_planning import constraints
from fitness.meal_planning.models import (
    MealPlan,
    MealPlanEntry,
    Recipe,
    RecipeIngredient,
    ShoppingList,
    ShoppingListItem,
)
from fitness.meal_planning.schemas import (
    MAX_PLAN_DAYS,
    Conflict,
    EntryIn,
    EntryOut,
    EntryUpdate,
    IngredientOut,
    Issue,
    PlanDay,
    PlanIn,
    PlanOut,
    PlanUpdate,
    RecipeIn,
    RecipeLog,
    RecipeOut,
    ShoppingItemIn,
)
from fitness.nutrition import service as nutrition
from fitness.nutrition.models import NUTRIENTS, Food, Meal
from fitness.nutrition.schemas import MealIn, MealItemIn, TargetOut, Totals
from fitness.profiles import service as profiles
from fitness.search import name_matches

KCAL_TOLERANCE = 0.10  # a day within 10% of its calorie target is on target
PROTEIN_FLOOR = 0.90


# --- nutrition of ingredients ---------------------------------------------------------


def _foods(db: Session, user_id: uuid.UUID, recipes: list[Recipe]) -> dict[uuid.UUID, Food]:
    ids = {i.food_id for r in recipes for i in r.ingredients if i.food_id}
    if not ids:
        return {}
    rows = db.scalars(select(Food).where(Food.user_id == user_id, Food.id.in_(ids)))
    return {f.id: f for f in rows}


def _ingredient(i: RecipeIngredient, foods: dict[uuid.UUID, Food]) -> IngredientOut:
    food = foods.get(i.food_id) if i.food_id else None
    if food is not None:
        nutrients = {
            n: None if getattr(food, n) is None else round(getattr(food, n) * i.quantity_g / 100, 2)
            for n in NUTRIENTS
        }
        source, name = "catalog", food.name
    else:
        nutrients = {n: getattr(i, n) for n in NUTRIENTS}
        name = i.name
        if nutrients["kcal"] is None:
            source = "unknown"  # its catalog food was deleted
        else:
            source = "estimated" if i.estimated else "entered"
    return IngredientOut(
        name=name,
        food_id=food.id if food else None,
        quantity_g=i.quantity_g,
        note=i.note,
        nutrition_source=source,
        **nutrients,
    )


def _sum(parts: list, factor: float = 1.0) -> Totals:
    totals = Totals()
    for n in NUTRIENTS:
        known = [getattr(p, n) for p in parts if getattr(p, n) is not None]
        if known:
            setattr(totals, n, round(sum(known) * factor, 2))
        if len(known) < len(parts):
            totals.incomplete.append(n)
    return totals


def _preferences(db: Session, user_id: uuid.UUID):
    return profiles.list_preferences(db, user_id)


def _conflicts(recipe: Recipe, ingredients: list[IngredientOut], preferences) -> list[Conflict]:
    return constraints.conflicts(preferences, [i.name for i in ingredients])


def recipe_out(
    db: Session, user_id: uuid.UUID, recipe: Recipe, *, foods=None, preferences=None
) -> RecipeOut:
    foods = _foods(db, user_id, [recipe]) if foods is None else foods
    preferences = _preferences(db, user_id) if preferences is None else preferences
    ingredients = [_ingredient(i, foods) for i in recipe.ingredients]
    totals = _sum(ingredients)
    estimated = sum(i.kcal or 0 for i in ingredients if i.nutrition_source == "estimated")
    return RecipeOut(
        id=recipe.id,
        name=recipe.name,
        description=recipe.description,
        servings=recipe.servings,
        ingredients=ingredients,
        instructions=recipe.instructions,
        tags=recipe.tags,
        prep_min=recipe.prep_min,
        cook_min=recipe.cook_min,
        source=recipe.source,
        archived_at=recipe.archived_at,
        totals=totals,
        per_serving=_sum(ingredients, 1 / recipe.servings),
        estimated_kcal_share=round(estimated / totals.kcal, 3) if totals.kcal else 0.0,
        conflicts=_conflicts(recipe, ingredients, preferences),
    )


# --- recipes --------------------------------------------------------------------------


def _apply_recipe(
    db: Session, user_id: uuid.UUID, recipe: Recipe, data: RecipeIn, *, estimated: bool
) -> None:
    for field in ("name", "description", "servings", "prep_min", "cook_min"):
        setattr(recipe, field, getattr(data, field))
    recipe.instructions = [step.strip() for step in data.instructions if step.strip()]
    recipe.tags = sorted({t.strip().lower() for t in data.tags if t.strip()})
    ingredients = []
    for position, item in enumerate(data.ingredients):
        if item.food_id is not None:
            food = nutrition.get_food(db, user_id, item.food_id)  # must be the user's own
            ingredients.append(
                RecipeIngredient(
                    user_id=user_id,
                    position=position,
                    food_id=food.id,
                    name=food.name,
                    quantity_g=item.quantity_g,
                    note=item.note,
                )  # fmt: skip
            )
        else:
            ingredients.append(
                RecipeIngredient(
                    user_id=user_id,
                    position=position,
                    name=item.name,
                    quantity_g=item.quantity_g,
                    note=item.note,
                    estimated=estimated,
                    **{n: getattr(item, n) for n in NUTRIENTS},
                )  # fmt: skip
            )
    recipe.ingredients = ingredients


def create_recipe(
    db: Session, user_id: uuid.UUID, data: RecipeIn, *, source: str = "user"
) -> Recipe:
    recipe = Recipe(user_id=user_id, source=source)
    _apply_recipe(db, user_id, recipe, data, estimated=source == "ai_generated")
    db.add(recipe)
    db.flush()
    return recipe


def get_recipe(db: Session, user_id: uuid.UUID, recipe_id: uuid.UUID) -> Recipe:
    recipe = db.scalar(select(Recipe).where(Recipe.id == recipe_id, Recipe.user_id == user_id))
    if recipe is None:
        raise NotFoundError("recipe not found")
    return recipe


def list_recipes(
    db: Session,
    user_id: uuid.UUID,
    q: str | None = None,
    tag: str | None = None,
    include_archived: bool = False,
    limit: int = 100,
) -> list[Recipe]:
    stmt = select(Recipe).where(Recipe.user_id == user_id, name_matches(Recipe.name, q))
    if not include_archived:
        stmt = stmt.where(Recipe.archived_at.is_(None))
    if tag:
        stmt = stmt.where(Recipe.tags.contains([tag.lower()]))
    return list(db.scalars(stmt.order_by(Recipe.name).limit(limit)))


def replace_recipe(db: Session, user_id: uuid.UUID, recipe_id: uuid.UUID, data: RecipeIn) -> Recipe:
    recipe = get_recipe(db, user_id, recipe_id)
    # Edited by the user: the numbers are now theirs, whoever wrote the first version.
    _apply_recipe(db, user_id, recipe, data, estimated=False)
    recipe.source = "user"
    db.flush()
    db.refresh(recipe)
    return recipe


def delete_recipe(db: Session, user_id: uuid.UUID, recipe_id: uuid.UUID) -> str:
    """Deleted, or archived when a meal plan still refers to it."""
    recipe = get_recipe(db, user_id, recipe_id)
    used = db.scalar(select(MealPlanEntry.id).where(MealPlanEntry.recipe_id == recipe.id).limit(1))
    if used is not None:
        recipe.archived_at = recipe.archived_at or datetime.now(UTC)
        db.flush()
        return "archived"
    db.delete(recipe)
    db.flush()
    return "deleted"


def _meal_from_recipe(
    db: Session, user_id: uuid.UUID, recipe: Recipe, data: RecipeLog, key: str | None
) -> Meal:
    """Eating `servings` of a recipe, as an ordinary meal: one item per ingredient, with
    the same provenance rules as any other meal."""
    factor = data.servings / recipe.servings
    foods = _foods(db, user_id, [recipe])
    items = []
    for raw in recipe.ingredients:
        ingredient = _ingredient(raw, foods)
        grams = round(raw.quantity_g * factor, 1)
        if ingredient.nutrition_source == "catalog":
            items.append(
                MealItemIn(
                    food_id=raw.food_id, quantity_g=grams, identification_method="saved_meal"
                )
            )
        elif ingredient.nutrition_source == "unknown":
            raise DomainError(
                f"'{recipe.name}' has an ingredient with unknown nutrition ('{raw.name}'); "
                "edit the recipe first"
            )
        else:
            scaled = {
                n: None
                if getattr(ingredient, n) is None
                else round(getattr(ingredient, n) * factor, 2)
                for n in NUTRIENTS
            }
            items.append(
                MealItemIn(
                    name=raw.name,
                    quantity_g=grams,
                    identification_method="saved_meal",
                    nutrition_source="ai_estimated" if raw.estimated else "user_entered",
                    **scaled,
                )
            )
    meal_in = MealIn(
        occurred_at=data.occurred_at, meal_type=data.meal_type, name=recipe.name, items=items
    )
    meal, _ = nutrition.log_meal(db, user_id, meal_in, key)
    return meal


def log_recipe(
    db: Session,
    user_id: uuid.UUID,
    recipe_id: uuid.UUID,
    data: RecipeLog,
    idempotency_key: str | None = None,
) -> Meal:
    return _meal_from_recipe(db, user_id, get_recipe(db, user_id, recipe_id), data, idempotency_key)


# --- plans ----------------------------------------------------------------------------


def _check_span(dates: list[date]) -> tuple[date, date]:
    start, end = min(dates), max(dates)
    if (end - start).days >= MAX_PLAN_DAYS:
        raise DomainError(f"a meal plan may span at most {MAX_PLAN_DAYS} days")
    return start, end


def _entry(db: Session, user_id: uuid.UUID, data: EntryIn, position: int) -> MealPlanEntry:
    recipe = get_recipe(db, user_id, data.recipe_id)
    if recipe.archived_at is not None:
        raise DomainError(f"recipe '{recipe.name}' is archived")
    return MealPlanEntry(
        user_id=user_id, date=data.date, slot=data.slot, position=position,
        recipe_id=recipe.id, servings=data.servings,
    )  # fmt: skip


def create_plan(
    db: Session,
    user_id: uuid.UUID,
    data: PlanIn,
    *,
    source: str = "user",
    model: str | None = None,
    generation_notes: list[dict] | None = None,
) -> MealPlan:
    start, end = _check_span([e.date for e in data.entries])
    plan = MealPlan(
        user_id=user_id,
        name=data.name or f"Meal plan from {start:%d %b}",
        start_date=start,
        end_date=end,
        status=data.status,
        notes=data.notes,
        source=source,
        model=model,
        generation_notes=generation_notes or [],
        entries=[_entry(db, user_id, e, i) for i, e in enumerate(data.entries)],
    )
    db.add(plan)
    db.flush()
    return plan


def get_plan(db: Session, user_id: uuid.UUID, plan_id: uuid.UUID) -> MealPlan:
    plan = db.scalar(select(MealPlan).where(MealPlan.id == plan_id, MealPlan.user_id == user_id))
    if plan is None:
        raise NotFoundError("meal plan not found")
    return plan


def list_plans(db: Session, user_id: uuid.UUID, status: str | None = None) -> list[MealPlan]:
    stmt = select(MealPlan).where(MealPlan.user_id == user_id)
    if status:
        stmt = stmt.where(MealPlan.status == status)
    return list(db.scalars(stmt.order_by(MealPlan.start_date.desc(), MealPlan.id.desc())))


def plan_out(db: Session, user_id: uuid.UUID, plan: MealPlan) -> PlanOut:
    recipes = list({e.recipe_id: e.recipe for e in plan.entries}.values())
    foods = _foods(db, user_id, recipes)
    preferences = _preferences(db, user_id)
    by_recipe = {
        r.id: recipe_out(db, user_id, r, foods=foods, preferences=preferences) for r in recipes
    }
    targets = nutrition.list_targets(db, user_id)

    issues: list[Issue] = []
    for recipe in by_recipe.values():
        for c in recipe.conflicts:
            issues.append(
                Issue(
                    severity="blocker",
                    code="allergen_conflict" if c.kind == "allergy" else "diet_conflict",
                    message=f"'{recipe.name}' contains {c.ingredient}, which goes against "
                    f'your {c.kind.replace("_", " ")} "{c.constraint}"',
                    recipe_id=recipe.id,
                )
            )
        # Fibre is often unknown and no target depends on it; the others matter.
        unknown = [n for n in recipe.totals.incomplete if n != "fiber_g"]
        if unknown:
            issues.append(
                Issue(
                    severity="warning",
                    code="nutrition_incomplete",
                    message=f"'{recipe.name}' has ingredients with unknown "
                    f"{', '.join(unknown)}; its totals are a lower bound",
                    recipe_id=recipe.id,
                )
            )

    days = []
    for offset in range((plan.end_date - plan.start_date).days + 1):
        day = plan.start_date + timedelta(days=offset)
        entries = []
        for e in sorted((e for e in plan.entries if e.date == day), key=lambda e: e.position):
            per_serving = by_recipe[e.recipe_id].per_serving
            scaled = {
                n: None
                if getattr(per_serving, n) is None
                else round(getattr(per_serving, n) * e.servings, 2)
                for n in NUTRIENTS
            }
            entries.append(
                EntryOut(
                    id=e.id,
                    date=e.date,
                    slot=e.slot,
                    recipe_id=e.recipe_id,
                    recipe_name=e.recipe.name,
                    servings=e.servings,
                    meal_id=e.meal_id,
                    **scaled,
                )  # fmt: skip
            )
        totals = _sum(entries)
        target = nutrition.target_on(targets, day)
        fraction = None
        if entries and target is not None and target.kcal and totals.kcal is not None:
            fraction = round(totals.kcal / target.kcal, 3)
            if abs(fraction - 1) > KCAL_TOLERANCE:
                issues.append(
                    Issue(
                        severity="warning",
                        code="kcal_off_target",
                        message=f"{day:%a %d %b}: {totals.kcal:.0f} kcal planned against a "
                        f"target of {target.kcal:.0f} ({fraction:.0%})",
                        date=day,
                    )
                )
        if entries and target is not None and target.protein_g and totals.protein_g is not None:
            if totals.protein_g < target.protein_g * PROTEIN_FLOOR:
                issues.append(
                    Issue(
                        severity="warning",
                        code="protein_below_target",
                        message=f"{day:%a %d %b}: {totals.protein_g:.0f} g protein planned "
                        f"against a target of {target.protein_g:.0f} g",
                        date=day,
                    )
                )
        days.append(
            PlanDay(
                date=day,
                entries=entries,
                totals=totals,
                target=TargetOut.model_validate(target) if target else None,
                kcal_fraction_of_target=fraction,
            )  # fmt: skip
        )
    return PlanOut(
        id=plan.id, name=plan.name, start_date=plan.start_date, end_date=plan.end_date,
        status=plan.status, notes=plan.notes, source=plan.source, model=plan.model,
        created_at=plan.created_at, days=days, issues=issues,
        generation_notes=plan.generation_notes,
    )  # fmt: skip


def blockers(db: Session, user_id: uuid.UUID, plan: MealPlan) -> list[Issue]:
    return [i for i in plan_out(db, user_id, plan).issues if i.severity == "blocker"]


def update_plan(
    db: Session,
    user_id: uuid.UUID,
    plan_id: uuid.UUID,
    data: PlanUpdate,
    *,
    acknowledge_conflicts: bool = False,
) -> MealPlan:
    plan = get_plan(db, user_id, plan_id)
    sent = data.model_fields_set
    if "name" in sent and data.name is not None:
        plan.name = data.name
    if "notes" in sent:
        plan.notes = data.notes
    if "status" in sent and data.status is not None and data.status != plan.status:
        if data.status == "active" and not acknowledge_conflicts:
            found = blockers(db, user_id, plan)
            if found:
                raise ConflictError(
                    "this plan goes against your allergies or diet: "
                    + "; ".join(i.message for i in found[:5])
                )
        plan.status = data.status
    db.flush()
    return plan


def delete_plan(db: Session, user_id: uuid.UUID, plan_id: uuid.UUID) -> None:
    """Discarding a generated draft also removes the recipes generated for it, unless
    the user edited them or another plan uses them."""
    plan = get_plan(db, user_id, plan_id)
    orphans = (
        {e.recipe_id for e in plan.entries if e.recipe.source == "ai_generated"}
        if plan.source == "ai_generated" and plan.status == "draft"
        else set()
    )
    db.delete(plan)
    db.flush()
    for recipe_id in orphans:
        used = db.scalar(
            select(MealPlanEntry.id).where(MealPlanEntry.recipe_id == recipe_id).limit(1)
        )
        if used is None:
            db.delete(get_recipe(db, user_id, recipe_id))
    db.flush()


def _respan(plan: MealPlan) -> None:
    if plan.entries:
        plan.start_date, plan.end_date = _check_span([e.date for e in plan.entries])


def add_entry(db: Session, user_id: uuid.UUID, plan_id: uuid.UUID, data: EntryIn) -> MealPlan:
    plan = get_plan(db, user_id, plan_id)
    position = max((e.position for e in plan.entries), default=-1) + 1
    plan.entries.append(_entry(db, user_id, data, position))
    _respan(plan)
    db.flush()
    return plan


def _find_entry(plan: MealPlan, entry_id: uuid.UUID) -> MealPlanEntry:
    entry = next((e for e in plan.entries if e.id == entry_id), None)
    if entry is None:
        raise NotFoundError("meal plan entry not found")
    return entry


def update_entry(
    db: Session, user_id: uuid.UUID, plan_id: uuid.UUID, entry_id: uuid.UUID, data: EntryUpdate
) -> MealPlan:
    plan = get_plan(db, user_id, plan_id)
    entry = _find_entry(plan, entry_id)
    if entry.meal_id is not None:
        raise ConflictError("this entry was already logged as eaten; edit the meal instead")
    changes = data.model_dump(exclude_unset=True, exclude_none=True)
    if "recipe_id" in changes:
        recipe = get_recipe(db, user_id, changes["recipe_id"])
        if recipe.archived_at is not None:
            raise DomainError(f"recipe '{recipe.name}' is archived")
    for field, value in changes.items():
        setattr(entry, field, value)
    _respan(plan)
    db.flush()
    db.refresh(plan)
    return plan


def delete_entry(
    db: Session, user_id: uuid.UUID, plan_id: uuid.UUID, entry_id: uuid.UUID
) -> MealPlan:
    plan = get_plan(db, user_id, plan_id)
    plan.entries.remove(_find_entry(plan, entry_id))
    _respan(plan)
    db.flush()
    return plan


def log_entry(
    db: Session, user_id: uuid.UUID, plan_id: uuid.UUID, entry_id: uuid.UUID, data: RecipeLog
) -> Meal:
    """The user ate what was planned: record it as a meal. Logging twice returns the
    same meal. `servings` defaults to the planned amount."""
    plan = get_plan(db, user_id, plan_id)
    entry = _find_entry(plan, entry_id)
    if "servings" not in data.model_fields_set:
        data = data.model_copy(update={"servings": entry.servings})
    if data.meal_type is None:
        data = data.model_copy(update={"meal_type": entry.slot})
    meal = _meal_from_recipe(db, user_id, entry.recipe, data, f"plan-entry:{entry.id}")
    entry.meal_id = meal.id
    db.flush()
    return meal


def fit_to_targets(db: Session, user_id: uuid.UUID, plan: MealPlan) -> int:
    """Change servings so each day's calories meet that day's target.
    Arithmetic, not judgement: the recipes stay the same, the portions change, in
    quarter servings. Returns the number of days changed. Days without a target, and
    entries already eaten, are left alone."""
    changed = 0
    for day in plan_out(db, user_id, plan).days:
        if day.kcal_fraction_of_target is None or day.target is None:
            continue
        if abs(day.kcal_fraction_of_target - 1) <= KCAL_TOLERANCE:
            continue
        per_serving = {e.id: e.kcal / e.servings for e in day.entries if e.kcal}
        fixed = sum(e.kcal or 0 for e in day.entries if e.meal_id is not None)
        entries = [
            e for e in plan.entries
            if e.date == day.date and e.meal_id is None and e.id in per_serving
        ]  # fmt: skip
        if not entries:
            continue
        # Scale everything by one factor first, never below half or above double...
        factor = min(max(1 / day.kcal_fraction_of_target, 0.5), 2.0)
        for entry in entries:
            entry.servings = max(round(entry.servings * factor * 4) / 4, 0.25)

        # ...then nudge single meals a quarter serving at a time while that gets closer.
        for _ in range(12):
            planned = fixed + sum(per_serving[e.id] * e.servings for e in entries)
            gap = day.target.kcal - planned
            if abs(gap) <= day.target.kcal * KCAL_TOLERANCE / 2:
                break
            step = 0.25 if gap > 0 else -0.25
            movable = [e for e in entries if e.servings + step >= 0.25]
            best = min(movable, key=lambda e: abs(gap - step * per_serving[e.id]), default=None)
            if best is None or abs(gap - step * per_serving[best.id]) >= abs(gap):
                break
            best.servings += step
        changed += 1
    db.flush()
    return changed


def planned_on(db: Session, user_id: uuid.UUID, day: date) -> list[MealPlanEntry]:
    """What active plans say for one day."""
    return list(
        db.scalars(
            select(MealPlanEntry)
            .join(MealPlan, MealPlan.id == MealPlanEntry.plan_id)
            .where(
                MealPlanEntry.user_id == user_id,
                MealPlanEntry.date == day,
                MealPlan.status == "active",
            )
            .order_by(MealPlanEntry.position)
        )
    )


# --- shopping lists -------------------------------------------------------------------


def build_shopping_list(db: Session, user_id: uuid.UUID, plan_id: uuid.UUID) -> ShoppingList:
    """Everything the plan's remaining meals need, added up by ingredient. Meals already
    logged as eaten are left out."""
    plan = get_plan(db, user_id, plan_id)
    needed: dict[tuple, dict] = {}
    for entry in plan.entries:
        if entry.meal_id is not None:
            continue
        factor = entry.servings / entry.recipe.servings
        for ingredient in entry.recipe.ingredients:
            key = (
                ("food", ingredient.food_id)
                if ingredient.food_id
                else ("name", ingredient.name.lower())
            )
            row = needed.setdefault(
                key,
                {
                    "name": ingredient.name,
                    "food_id": ingredient.food_id,
                    "grams": 0.0,
                    "used_in": [],
                },
            )
            row["grams"] += ingredient.quantity_g * factor
            if entry.recipe.name not in row["used_in"]:
                row["used_in"].append(entry.recipe.name)
    if not needed:
        raise DomainError("nothing left to shop for in this plan")
    rows = sorted(needed.values(), key=lambda r: r["name"].lower())
    shopping = ShoppingList(
        user_id=user_id,
        plan_id=plan.id,
        name=f"Shopping for {plan.name}",
        items=[
            ShoppingListItem(
                user_id=user_id,
                position=i,
                name=r["name"],
                food_id=r["food_id"],
                quantity_g=round(r["grams"], 1),
                used_in=r["used_in"],
            )  # fmt: skip
            for i, r in enumerate(rows)
        ],
    )
    db.add(shopping)
    db.flush()
    return shopping


def get_shopping_list(db: Session, user_id: uuid.UUID, list_id: uuid.UUID) -> ShoppingList:
    found = db.scalar(
        select(ShoppingList).where(ShoppingList.id == list_id, ShoppingList.user_id == user_id)
    )
    if found is None:
        raise NotFoundError("shopping list not found")
    return found


def list_shopping_lists(db: Session, user_id: uuid.UUID) -> list[ShoppingList]:
    return list(
        db.scalars(
            select(ShoppingList)
            .where(ShoppingList.user_id == user_id)
            .order_by(ShoppingList.id.desc())
        )
    )


def _item(shopping: ShoppingList, item_id: uuid.UUID) -> ShoppingListItem:
    item = next((i for i in shopping.items if i.id == item_id), None)
    if item is None:
        raise NotFoundError("shopping list item not found")
    return item


def check_item(
    db: Session, user_id: uuid.UUID, list_id: uuid.UUID, item_id: uuid.UUID, checked: bool
) -> ShoppingList:
    shopping = get_shopping_list(db, user_id, list_id)
    _item(shopping, item_id).checked = checked
    db.flush()
    return shopping


def add_item(
    db: Session, user_id: uuid.UUID, list_id: uuid.UUID, data: ShoppingItemIn
) -> ShoppingList:
    shopping = get_shopping_list(db, user_id, list_id)
    position = max((i.position for i in shopping.items), default=-1) + 1
    shopping.items.append(
        ShoppingListItem(
            user_id=user_id, position=position, name=data.name, quantity_g=data.quantity_g
        )
    )
    db.flush()
    return shopping


def remove_item(
    db: Session, user_id: uuid.UUID, list_id: uuid.UUID, item_id: uuid.UUID
) -> ShoppingList:
    shopping = get_shopping_list(db, user_id, list_id)
    shopping.items.remove(_item(shopping, item_id))
    db.flush()
    return shopping


def delete_shopping_list(db: Session, user_id: uuid.UUID, list_id: uuid.UUID) -> None:
    db.delete(get_shopping_list(db, user_id, list_id))
    db.flush()


def planned_brief(db: Session, user_id: uuid.UUID, day: date) -> list[dict]:
    """Today's planned meals in a few words each, for the dashboard and the agent."""
    found = []
    for entry in planned_on(db, user_id, day):
        per_serving = recipe_out(db, user_id, entry.recipe).per_serving
        found.append(
            {
                "plan_id": str(entry.plan_id),
                "entry_id": str(entry.id),
                "slot": entry.slot,
                "recipe": entry.recipe.name,
                "servings": entry.servings,
                "kcal": None
                if per_serving.kcal is None
                else round(per_serving.kcal * entry.servings),
                "eaten": entry.meal_id is not None,
            }
        )
    return found
