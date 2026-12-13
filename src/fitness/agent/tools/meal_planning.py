import uuid
from datetime import date

from pydantic import BaseModel, Field

from fitness.agent.tools.base import ToolContext, dump, tool
from fitness.errors import DomainError
from fitness.meal_planning import generation, service
from fitness.meal_planning.schemas import (
    GenerateIn,
    IngredientIn,
    PlanUpdate,
    RecipeIn,
    RecipeLog,
    Slot,
)
from fitness.nutrition import service as nutrition
from fitness.profiles import service as profiles


class RecipeSearch(BaseModel):
    q: str | None = Field(default=None, description="Part of a recipe name. Omit to list all.")


class PlanRef(BaseModel):
    plan_id: uuid.UUID | None = Field(
        default=None, description="Omit for the plan covering today, else the newest plan."
    )


class PlanRequest(BaseModel):
    start_date: date
    days: int = Field(default=7, ge=1, le=7)
    slots: list[Slot] = Field(default=["breakfast", "lunch", "dinner"], min_length=1, max_length=4)
    notes: str | None = Field(
        default=None,
        max_length=1000,
        description="What the user asked for, in their words: time, cuisine, budget, dishes.",
    )


class PlanActivate(BaseModel):
    plan_id: uuid.UUID


class PlannedMealLog(BaseModel):
    plan_id: uuid.UUID
    entry_id: uuid.UUID
    servings: float | None = Field(
        default=None, gt=0, le=20, description="Only if they ate a different amount than planned."
    )


class AgentIngredient(IngredientIn):
    numbers_from_user: bool = Field(
        default=False, description="True only if the user stated these nutrient numbers."
    )


class AgentRecipe(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    servings: float = Field(default=1, gt=0, le=100)
    ingredients: list[AgentIngredient] = Field(min_length=1, max_length=40)
    instructions: list[str] = Field(default=[], max_length=20)


class ShoppingRequest(BaseModel):
    plan_id: uuid.UUID


def _recipe_brief(out) -> dict:
    return {
        "id": str(out.id),
        "name": out.name,
        "servings": out.servings,
        "per_serving": out.per_serving.model_dump(exclude_none=True, exclude={"incomplete"}),
        "estimated_kcal_share": out.estimated_kcal_share,
        "conflicts": dump(out.conflicts),
        "tags": out.tags,
    }


def _plan_brief(out) -> dict:
    """The plan without the recipe-level detail a model does not need."""
    return {
        "id": str(out.id),
        "name": out.name,
        "status": out.status,
        "source": out.source,
        "days": [
            {
                "date": d.date.isoformat(),
                "meals": [
                    {
                        "entry_id": str(e.id),
                        "slot": e.slot,
                        "recipe": e.recipe_name,
                        "servings": e.servings,
                        "kcal": e.kcal,
                        "protein_g": e.protein_g,
                        "eaten": e.meal_id is not None,
                    }  # fmt: skip
                    for e in d.entries
                ],
                "kcal": d.totals.kcal,
                "protein_g": d.totals.protein_g,
                "kcal_fraction_of_target": d.kcal_fraction_of_target,
            }
            for d in out.days
        ],
        "issues": dump(out.issues),
        "generation_notes": out.generation_notes,
    }


@tool(
    "list_recipes",
    "The user's saved recipes with nutrition per serving (computed from ingredients). "
    "'conflicts' lists ingredients that go against their allergies or diet.",
    RecipeSearch,
)
def list_recipes(ctx: ToolContext, args: RecipeSearch):
    found = service.list_recipes(ctx.db, ctx.user_id, args.q, limit=40)
    return [_recipe_brief(service.recipe_out(ctx.db, ctx.user_id, r)) for r in found]


@tool(
    "get_meal_plan",
    "A meal plan: what is planned each day, computed totals against targets, and issues. "
    "A plan is an intention; 'eaten' is true only for meals the user logged.",
    PlanRef,
)
def get_meal_plan(ctx: ToolContext, args: PlanRef):
    if args.plan_id:
        plan = service.get_plan(ctx.db, ctx.user_id, args.plan_id)
    else:
        today = profiles.today(ctx.db, ctx.user_id)
        plans = service.list_plans(ctx.db, ctx.user_id)
        current = [p for p in plans if p.status == "active" and p.start_date <= today <= p.end_date]
        plan = (current or plans or [None])[0]
        if plan is None:
            return {"plan": None, "note": "the user has no meal plans"}
    return _plan_brief(service.plan_out(ctx.db, ctx.user_id, plan))


@tool(
    "draft_meal_plan",
    "Draft a meal plan for up to 7 days from the user's targets, allergies, diet, food "
    "notes and saved recipes. Slow (minutes). The result is a DRAFT: nothing is planned "
    "until the user activates it. Report its issues and generation_notes to the user.",
    PlanRequest,
    policy="auto",
    summarize=lambda a: f"Draft a {a.days}-day meal plan from {a.start_date:%a %d %b}",
)
def draft_meal_plan(ctx: ToolContext, args: PlanRequest):
    plan = generation.generate(ctx.db, ctx.user_id, ctx.inference, GenerateIn(**args.model_dump()))
    return _plan_brief(service.plan_out(ctx.db, ctx.user_id, plan))


@tool(
    "activate_meal_plan",
    "Make a draft meal plan the user's active plan. Refused if it goes against an allergy "
    "or dietary restriction; only the user can override that, outside this chat.",
    PlanActivate,
    policy="approval",
    summarize=lambda a: "Activate the meal plan",
)
def activate_meal_plan(ctx: ToolContext, args: PlanActivate):
    plan = service.update_plan(ctx.db, ctx.user_id, args.plan_id, PlanUpdate(status="active"))
    return {"plan_id": str(plan.id), "status": plan.status}


@tool(
    "log_planned_meal",
    "Record that the user ate a planned meal (entry_id from get_meal_plan). Only when the "
    "user says they ate it.",
    PlannedMealLog,
    policy="approval",
    summarize=lambda a: "Log a planned meal as eaten",
)
def log_planned_meal(ctx: ToolContext, args: PlannedMealLog):
    data = RecipeLog(servings=args.servings) if args.servings else RecipeLog.model_construct()
    meal = service.log_entry(ctx.db, ctx.user_id, args.plan_id, args.entry_id, data)
    return dump(nutrition.meal_out(meal))


@tool(
    "save_recipe",
    "Save a recipe the user described. Each ingredient is a catalog food (food_id) and "
    "grams, or a name, grams and the nutrients of that weight. Nutrient numbers you "
    "supply are stored as estimates unless the user stated them.",
    AgentRecipe,
    policy="approval",
    summarize=lambda a: f"Save recipe '{a.name}' ({len(a.ingredients)} ingredients)",
)
def save_recipe(ctx: ToolContext, args: AgentRecipe):
    data = RecipeIn(
        name=args.name,
        servings=args.servings,
        instructions=args.instructions,
        ingredients=[
            IngredientIn(**i.model_dump(exclude={"numbers_from_user"})) for i in args.ingredients
        ],
    )
    recipe = service.create_recipe(ctx.db, ctx.user_id, data, source="ai_generated")
    for row, given in zip(recipe.ingredients, args.ingredients, strict=True):
        row.estimated = row.food_id is None and not given.numbers_from_user
    ctx.db.flush()
    return _recipe_brief(service.recipe_out(ctx.db, ctx.user_id, recipe))


@tool(
    "make_shopping_list",
    "Build a shopping list for a meal plan: every ingredient its remaining meals need, "
    "added up, in grams.",
    ShoppingRequest,
    policy="auto",
    summarize=lambda a: "Build a shopping list",
)
def make_shopping_list(ctx: ToolContext, args: ShoppingRequest):
    shopping = service.build_shopping_list(ctx.db, ctx.user_id, args.plan_id)
    if not shopping.items:
        raise DomainError("the plan needs nothing")
    return {
        "shopping_list_id": str(shopping.id),
        "items": [{"name": i.name, "grams": i.quantity_g} for i in shopping.items],
    }
