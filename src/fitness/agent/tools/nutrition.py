from datetime import date, timedelta
from typing import Self

from pydantic import BaseModel, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from fitness.agent.tools.base import DateRange, ToolContext, check_range, dump, tool
from fitness.errors import DomainError, NotFoundError
from fitness.integrations.food_data.registry import resolve
from fitness.nutrition import analytics, service
from fitness.nutrition.schemas import (
    FoodCandidateOut,
    FoodImport,
    FoodOut,
    MealIn,
    MealItemIn,
    NutritionSource,
    TargetIn,
    TargetOut,
)
from fitness.profiles.service import today


class Window(BaseModel):
    window_days: int = Field(default=7, ge=1, le=366)
    end: date | None = Field(
        default=None, description="Last day of the window. Default: yesterday."
    )


class Query(BaseModel):
    query: str = Field(min_length=2, max_length=100)
    limit: int = Field(default=8, ge=1, le=25)


@tool(
    "get_nutrition_summary",
    "Average daily intake per nutrient and adherence to targets over a window. Reports how "
    "many days each average is based on; days without data are excluded, never counted as zero.",
    Window,
)
def get_nutrition_summary(ctx: ToolContext, args: Window):
    end = args.end or today(ctx.db, ctx.user_id) - timedelta(days=1)
    return dump(
        analytics.summary(ctx.db, ctx.user_id, end - timedelta(days=args.window_days - 1), end)
    )


@tool(
    "get_nutrition_days",
    "Per-day nutrient totals, logging status (complete/partial/unmarked/missing) and the "
    "target in force, for a date range.",
    DateRange,
)
def get_nutrition_days(ctx: ToolContext, args: DateRange):
    check_range(args.start, args.end)
    return dump(analytics.daily(ctx.db, ctx.user_id, args.start, args.end))


@tool(
    "list_meals", "The meals logged in a date range, with every item and its provenance.", DateRange
)
def list_meals(ctx: ToolContext, args: DateRange):
    check_range(args.start, args.end)
    return [
        dump(service.meal_out(m))
        for m in service.list_meals(ctx.db, ctx.user_id, args.start, args.end)
    ]


@tool(
    "search_food_catalog",
    "Search the user's own food catalog (foods they created or imported). Returns food ids "
    "usable in log_meal, with nutrients per 100 g and named servings.",
    Query,
)
def search_food_catalog(ctx: ToolContext, args: Query):
    foods = service.search_foods(ctx.db, ctx.user_id, args.query, args.limit)
    return [dump(FoodOut.model_validate(f)) for f in foods]


@tool(
    "search_food_database",
    "Search the USDA food database for a food that is not in the user's catalog. Results "
    "must be imported with import_food before they can be logged.",
    Query,
)
def search_food_database(ctx: ToolContext, args: Query):
    found = resolve(ctx.food_providers, "usda_fdc").search(args.query, args.limit)
    return [dump(FoodCandidateOut(**vars(c))) for c in found]


@tool(
    "import_food",
    "Copy a food from the external database into the user's catalog and return its food id.",
    FoodImport,
    policy="auto",
    summarize=lambda a: f"Import food {a.external_id} from {a.provider}",
)
def import_food(ctx: ToolContext, args: FoodImport):
    candidate = resolve(ctx.food_providers, args.provider).get(args.external_id)
    if candidate is None:
        raise NotFoundError("food not found at provider")
    return dump(FoodOut.model_validate(service.import_food(ctx.db, ctx.user_id, candidate)))


class AgentMealItem(MealItemIn):
    """A meal item as the agent may describe it. Two things are not the model's to say:
    whether the user confirmed it, and (by omission) that its own numbers are facts."""

    name: str | None = Field(
        default=None, min_length=1, max_length=200, description="Required without food_id."
    )
    kcal: float | None = Field(
        default=None,
        ge=0,
        le=100000,
        description="Calories of the whole portion eaten, not per 100 g. Required without "
        "food_id (your estimate if the user gave none); omit with food_id.",
    )
    nutrition_source: NutritionSource | None = Field(
        default=None,
        description="Only for items without food_id. 'user_entered' or 'nutrition_label' when "
        "the user gave you the numbers; otherwise leave unset and it is recorded as your estimate.",
    )
    user_confirmed: SkipJsonSchema[bool] = False

    @model_validator(mode="after")
    def _estimates_are_labelled(self) -> Self:
        if self.food_id is None and self.nutrition_source is None:
            self.nutrition_source = "ai_estimated"
        return self


class AgentMealIn(MealIn):
    items: list[AgentMealItem] = Field(min_length=1, max_length=100)


def _meal_summary(a: AgentMealIn) -> str:
    what = a.name or a.meal_type or "meal"
    estimated = sum(1 for i in a.items if i.nutrition_source == "ai_estimated")
    note = f", {estimated} estimated by the assistant" if estimated else ""
    return f"Log {what} with {len(a.items)} item{'s' if len(a.items) != 1 else ''}{note}"


@tool(
    "log_meal",
    "Log a meal the user says they ate. Always call search_food_catalog first: an item with "
    "a food_id needs only quantity_g (grams) or a named serving, and the backend computes "
    "its nutrients. Only when no catalog or database food matches, give the item a name "
    "and your own estimate of kcal (and macros if you can) with an honest "
    "portion_confidence. Never ask the user for calories you could look up or estimate.",
    AgentMealIn,
    policy="approval",
    configurable=True,
    summarize=_meal_summary,
)
def log_meal(ctx: ToolContext, args: AgentMealIn):
    for item in args.items:
        # Confirmed means the user approved this exact action, never the model's say-so.
        item.user_confirmed = ctx.user_approved
    meal, _ = service.log_meal(ctx.db, ctx.user_id, args, ctx.idempotency_key)
    return dump(service.meal_out(meal))


# The lowest daily calorie target the assistant may propose. A person can still set
# any target themselves through the app; this only bounds what the model can ask for.
AGENT_MIN_KCAL_TARGET = 1200


@tool(
    "set_nutrition_target",
    "Set the user's daily nutrition targets from a date onward (a new target version).",
    TargetIn,
    policy="approval",
    summarize=lambda a: (
        "Set daily nutrition targets" + (f" from {a.effective_from}" if a.effective_from else "")
    ),
)
def set_nutrition_target(ctx: ToolContext, args: TargetIn):
    if args.kcal is not None and args.kcal < AGENT_MIN_KCAL_TARGET:
        raise DomainError(
            f"{args.kcal:g} kcal/day is below {AGENT_MIN_KCAL_TARGET}, the lowest target the "
            "assistant may propose. Explain why and suggest a safer target; very-low-calorie "
            "diets need medical supervision."
        )
    return dump(TargetOut.model_validate(service.set_target(ctx.db, ctx.user_id, args)))
