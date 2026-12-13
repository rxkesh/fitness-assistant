import uuid

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.integrations.inference.provider import InferenceProvider
from fitness.integrations.inference.registry import get_inference_provider
from fitness.meal_planning import generation, service
from fitness.meal_planning.schemas import (
    EntryIn,
    EntryUpdate,
    GenerateIn,
    PlanIn,
    PlanOut,
    PlanStatus,
    PlanSummary,
    PlanUpdate,
    RecipeIn,
    RecipeLog,
    RecipeOut,
    ShoppingItemIn,
    ShoppingItemUpdate,
    ShoppingListOut,
)
from fitness.nutrition import service as nutrition
from fitness.nutrition.schemas import MealOut

recipes_router = APIRouter(prefix="/v1/recipes", tags=["recipes"])
plans_router = APIRouter(prefix="/v1/meal-plans", tags=["meal plans"])
shopping_router = APIRouter(prefix="/v1/shopping-lists", tags=["shopping lists"])

User = Depends(get_current_user_id)
Db = Depends(get_session)
Inference = Depends(get_inference_provider)


# --- recipes --------------------------------------------------------------------------


@recipes_router.post("", response_model=RecipeOut, status_code=201)
def create_recipe(data: RecipeIn, user_id: uuid.UUID = User, db: Session = Db):
    """Save a recipe. Its nutrition is computed from the ingredients on every read."""
    recipe = service.create_recipe(db, user_id, data)
    db.commit()
    return service.recipe_out(db, user_id, recipe)


@recipes_router.get("", response_model=list[RecipeOut])
def list_recipes(
    q: str | None = None,
    tag: str | None = None,
    include_archived: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    found = service.list_recipes(db, user_id, q, tag, include_archived, limit)
    return [service.recipe_out(db, user_id, r) for r in found]


@recipes_router.get("/{recipe_id}", response_model=RecipeOut)
def get_recipe(recipe_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.recipe_out(db, user_id, service.get_recipe(db, user_id, recipe_id))


@recipes_router.put("/{recipe_id}", response_model=RecipeOut)
def replace_recipe(
    recipe_id: uuid.UUID, data: RecipeIn, user_id: uuid.UUID = User, db: Session = Db
):
    """Replace a recipe. Numbers you send become yours, not a model's estimate."""
    recipe = service.replace_recipe(db, user_id, recipe_id, data)
    db.commit()
    return service.recipe_out(db, user_id, recipe)


@recipes_router.delete("/{recipe_id}")
def delete_recipe(recipe_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Deletes the recipe, or archives it when a meal plan still refers to it."""
    result = service.delete_recipe(db, user_id, recipe_id)
    db.commit()
    return {"result": result}


@recipes_router.post("/{recipe_id}/log", response_model=MealOut, status_code=201)
def log_recipe(
    recipe_id: uuid.UUID,
    data: RecipeLog,
    idempotency_key: str | None = Header(default=None, max_length=200),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """Record eating some servings of a recipe as a meal."""
    meal = service.log_recipe(db, user_id, recipe_id, data, idempotency_key)
    db.commit()
    return nutrition.meal_out(meal)


# --- plans ----------------------------------------------------------------------------


def _out(db: Session, user_id: uuid.UUID, plan) -> PlanOut:
    db.refresh(plan)
    return service.plan_out(db, user_id, plan)


@plans_router.post("", response_model=PlanOut, status_code=201)
def create_plan(data: PlanIn, user_id: uuid.UUID = User, db: Session = Db):
    """Create a plan from your own recipes. `issues` lists anything that goes against
    your allergies, diet or targets."""
    plan = service.create_plan(db, user_id, data)
    db.commit()
    return _out(db, user_id, plan)


@plans_router.post("/generate", response_model=PlanOut, status_code=201)
def generate_plan(
    data: GenerateIn,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Inference,
):
    """Ask the model to draft a plan from your targets, allergies, diet and food notes.

    Returns a `draft`: nothing is planned until you set its status to `active`. This
    call waits for the model and can take several minutes.
    """
    plan = generation.generate(db, user_id, provider, data)
    db.commit()
    return _out(db, user_id, plan)


@plans_router.get("", response_model=list[PlanSummary])
def list_plans(status: PlanStatus | None = None, user_id: uuid.UUID = User, db: Session = Db):
    return service.list_plans(db, user_id, status)


@plans_router.get("/{plan_id}", response_model=PlanOut)
def get_plan(plan_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.plan_out(db, user_id, service.get_plan(db, user_id, plan_id))


@plans_router.patch("/{plan_id}", response_model=PlanOut)
def update_plan(
    plan_id: uuid.UUID,
    data: PlanUpdate,
    acknowledge_conflicts: bool = False,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """Rename, or change status. Activating a plan that goes against an allergy or
    dietary restriction is refused (409) unless `acknowledge_conflicts=true`."""
    plan = service.update_plan(
        db, user_id, plan_id, data, acknowledge_conflicts=acknowledge_conflicts
    )
    db.commit()
    return _out(db, user_id, plan)


@plans_router.delete("/{plan_id}", status_code=204)
def delete_plan(plan_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_plan(db, user_id, plan_id)
    db.commit()
    return Response(status_code=204)


@plans_router.post("/{plan_id}/fit", response_model=PlanOut)
def fit_plan(plan_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Scale each day's portions so its calories meet that day's target."""
    plan = service.get_plan(db, user_id, plan_id)
    service.fit_to_targets(db, user_id, plan)
    db.commit()
    return _out(db, user_id, plan)


@plans_router.post("/{plan_id}/entries", response_model=PlanOut, status_code=201)
def add_entry(plan_id: uuid.UUID, data: EntryIn, user_id: uuid.UUID = User, db: Session = Db):
    plan = service.add_entry(db, user_id, plan_id, data)
    db.commit()
    return _out(db, user_id, plan)


@plans_router.patch("/{plan_id}/entries/{entry_id}", response_model=PlanOut)
def update_entry(
    plan_id: uuid.UUID,
    entry_id: uuid.UUID,
    data: EntryUpdate,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """Swap the recipe, change servings, or move the meal to another day or slot."""
    plan = service.update_entry(db, user_id, plan_id, entry_id, data)
    db.commit()
    return _out(db, user_id, plan)


@plans_router.delete("/{plan_id}/entries/{entry_id}", response_model=PlanOut)
def delete_entry(
    plan_id: uuid.UUID, entry_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db
):
    plan = service.delete_entry(db, user_id, plan_id, entry_id)
    db.commit()
    return _out(db, user_id, plan)


@plans_router.post("/{plan_id}/entries/{entry_id}/log", response_model=MealOut, status_code=201)
def log_entry(
    plan_id: uuid.UUID,
    entry_id: uuid.UUID,
    data: RecipeLog | None = None,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """You ate what was planned: record it as a meal. Calling it again returns the same
    meal. Send `servings` if you ate a different amount than planned."""
    meal = service.log_entry(db, user_id, plan_id, entry_id, data or RecipeLog.model_construct())
    db.commit()
    return nutrition.meal_out(meal)


@plans_router.post("/{plan_id}/shopping-list", response_model=ShoppingListOut, status_code=201)
def build_shopping_list(plan_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Add up every ingredient the plan's remaining meals need."""
    shopping = service.build_shopping_list(db, user_id, plan_id)
    db.commit()
    return shopping


# --- shopping lists -------------------------------------------------------------------


@shopping_router.get("", response_model=list[ShoppingListOut])
def list_shopping_lists(user_id: uuid.UUID = User, db: Session = Db):
    return service.list_shopping_lists(db, user_id)


@shopping_router.get("/{list_id}", response_model=ShoppingListOut)
def get_shopping_list(list_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    return service.get_shopping_list(db, user_id, list_id)


@shopping_router.post("/{list_id}/items", response_model=ShoppingListOut, status_code=201)
def add_item(list_id: uuid.UUID, data: ShoppingItemIn, user_id: uuid.UUID = User, db: Session = Db):
    shopping = service.add_item(db, user_id, list_id, data)
    db.commit()
    db.refresh(shopping)
    return shopping


@shopping_router.patch("/{list_id}/items/{item_id}", response_model=ShoppingListOut)
def check_item(
    list_id: uuid.UUID,
    item_id: uuid.UUID,
    data: ShoppingItemUpdate,
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    shopping = service.check_item(db, user_id, list_id, item_id, data.checked)
    db.commit()
    return shopping


@shopping_router.delete("/{list_id}/items/{item_id}", response_model=ShoppingListOut)
def remove_item(
    list_id: uuid.UUID, item_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db
):
    shopping = service.remove_item(db, user_id, list_id, item_id)
    db.commit()
    return shopping


@shopping_router.delete("/{list_id}", status_code=204)
def delete_shopping_list(list_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    service.delete_shopping_list(db, user_id, list_id)
    db.commit()
    return Response(status_code=204)
