"""Imports every ORM model so Base.metadata is complete (Alembic, tests)."""

from fitness.agent.models import AgentMessage, AgentRun, AgentSession, ProposedAction
from fitness.coaching.models import CoachingReview
from fitness.goals.models import Goal
from fitness.identity.models import User
from fitness.meal_planning.models import (
    MealPlan,
    MealPlanEntry,
    Recipe,
    RecipeIngredient,
    ShoppingList,
    ShoppingListItem,
)
from fitness.nutrition.models import (
    Food,
    Meal,
    MealDraft,
    MealDraftImage,
    MealItem,
    NutritionDay,
    NutritionTarget,
)
from fitness.observations.models import Observation
from fitness.proactive.models import Notification, ProactiveSettings
from fitness.profiles.models import UserPreference, UserProfile
from fitness.recovery.models import RecoveryCheckin
from fitness.scheduling.models import ScheduledEvent
from fitness.training.models import (
    Exercise,
    ExerciseSet,
    ProgramDay,
    ProgramVersion,
    TemplateExercise,
    TrainingProgram,
    WorkoutSession,
    WorkoutTemplate,
)

__all__ = [
    "AgentMessage",
    "AgentRun",
    "AgentSession",
    "ProposedAction",
    "CoachingReview",
    "RecoveryCheckin",
    "Exercise",
    "ExerciseSet",
    "ProgramDay",
    "ProgramVersion",
    "TemplateExercise",
    "TrainingProgram",
    "WorkoutSession",
    "WorkoutTemplate",
    "Food",
    "Goal",
    "Meal",
    "MealDraft",
    "MealDraftImage",
    "MealItem",
    "MealPlan",
    "MealPlanEntry",
    "Recipe",
    "RecipeIngredient",
    "ShoppingList",
    "ShoppingListItem",
    "NutritionDay",
    "NutritionTarget",
    "Notification",
    "Observation",
    "ProactiveSettings",
    "ScheduledEvent",
    "User",
    "UserPreference",
    "UserProfile",
]
