"""Checking ingredients against what the user said they cannot or will not eat.

A word list, on purpose: it is predictable, it runs on every read, and it does not
depend on a model noticing. It is a backstop, not a guarantee. It knows common names
of the major allergens and a few diets; it cannot know that a sauce contains fish or
that a brand uses nut flour. The UI and the agent say so.
"""

import re

from fitness.meal_planning.schemas import Conflict
from fitness.profiles.models import UserPreference

_GROUPS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut", "groundnut", "satay"),
    "tree nut": (
        "almond", "walnut", "cashew", "pecan", "pistachio", "hazelnut", "macadamia",
        "brazil nut", "pine nut", "praline", "marzipan", "nutella",
    ),
    "shellfish": (
        "shrimp", "prawn", "crab", "lobster", "crayfish", "crawfish", "langoustine",
        "scallop", "clam", "mussel", "oyster", "squid", "calamari", "octopus",
    ),
    "fish": (
        "fish", "salmon", "tuna", "cod", "haddock", "trout", "sardine", "anchov", "mackerel",
        "tilapia", "halibut", "sea bass", "herring", "pollock", "snapper", "swordfish",
    ),
    "dairy": (
        "milk", "cheese", "butter", "yogurt", "yoghurt", "cream", "whey", "casein", "ghee",
        "paneer", "kefir", "custard", "mozzarella", "parmesan", "cheddar", "feta", "ricotta",
    ),
    "egg": ("egg", "mayonnaise", "mayo", "meringue", "aioli"),
    "gluten": (
        "wheat", "flour", "bread", "pasta", "noodle", "barley", "rye", "couscous", "bulgur",
        "seitan", "cracker", "tortilla", "bagel", "spaghetti", "breadcrumb", "soy sauce",
    ),
    "soy": ("soy", "tofu", "edamame", "tempeh", "miso", "tamari"),
    "sesame": ("sesame", "tahini", "hummus"),
    "meat": (
        "beef", "pork", "chicken", "turkey", "lamb", "bacon", "ham", "sausage", "steak",
        "veal", "duck", "venison", "salami", "prosciutto", "chorizo", "mince", "meatball",
        "pepperoni", "gelatin", "lard",
    ),
    "honey": ("honey",),
}  # fmt: skip

# Words in a food name that mean it is not the thing the word list would take it for.
_NOT = {
    "dairy": ("coconut milk", "almond milk", "oat milk", "soy milk", "rice milk", "peanut butter",
              "almond butter", "cashew butter", "cocoa butter", "nut butter", "cream of tartar",
              "coconut cream", "butternut", "butter bean", "buttercup"),
    "egg": ("eggplant", "vegan mayo"),
    "gluten": ("almond flour", "rice flour", "coconut flour", "corn flour", "chickpea flour",
               "oat flour", "corn tortilla", "rice noodle", "gluten-free", "gluten free"),
    "meat": ("hamburger bun", "champagne", "graham"),
    "fish": ("goldfish",),
    "soy": (),
}  # fmt: skip

# What the user might write, and which groups it rules out.
_ALIASES: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut",), "nut": ("peanut", "tree nut"), "tree nut": ("tree nut",),
    "shellfish": ("shellfish",), "crustacean": ("shellfish",), "seafood": ("shellfish", "fish"),
    "fish": ("fish",), "dairy": ("dairy",), "milk": ("dairy",), "lactose": ("dairy",),
    "egg": ("egg",), "gluten": ("gluten",), "wheat": ("gluten",), "celiac": ("gluten",),
    "coeliac": ("gluten",), "soy": ("soy",), "soya": ("soy",), "sesame": ("sesame",),
    "vegetarian": ("meat", "fish", "shellfish"),
    "vegan": ("meat", "fish", "shellfish", "dairy", "egg", "honey"),
    "pescatarian": ("meat",), "pescetarian": ("meat",),
    "pork": (), "halal": (), "kosher": (),
}  # fmt: skip


def _singular(word: str) -> str:
    """A stem that the singular and the plural both start with."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3]  # strawberries, strawberry -> strawberr
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _terms(constraint: str) -> list[tuple[str, str | None]]:
    """(word to look for, group it came from) for one thing the user wrote."""
    text = constraint.lower()
    found: list[tuple[str, str | None]] = []
    for alias, groups in _ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}", text):
            for group in groups:
                found += [(term, group) for term in _GROUPS[group]]
    # Always also look for the user's own words: "pork", "cilantro", "kiwi".
    for word in re.findall(r"[a-z]{3,}", text):
        if word not in ("allergy", "allergic", "free", "intolerance", "intolerant", "the", "and",
                        "not", "any", "all", "diet", "eat", "avoid", "products"):  # fmt: skip
            found.append((_singular(word), None))
    return found


def conflicts(preferences: list[UserPreference], ingredient_names: list[str]) -> list[Conflict]:
    """Ingredients that match an active allergy or dietary restriction."""
    found: list[Conflict] = []
    seen = set()
    for preference in preferences:
        if preference.kind not in ("allergy", "dietary_restriction"):
            continue
        # Diet words like "vegetarian" describe the person, not a food to look for.
        diet_words = {a for a in _ALIASES if a in preference.value.lower() and _ALIASES[a]}
        for name in ingredient_names:
            lowered = name.lower()
            for term, group in _terms(preference.value):
                if group is None and term in {_singular(d) for d in diet_words}:
                    continue
                if not re.search(rf"\b{re.escape(term)}", lowered):
                    continue
                if group and any(exception in lowered for exception in _NOT.get(group, ())):
                    continue
                key = (preference.kind, preference.value, name)
                if key not in seen:
                    seen.add(key)
                    found.append(
                        Conflict(kind=preference.kind, constraint=preference.value, ingredient=name)
                    )
                break
    return found
