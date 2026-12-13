"""USDA FoodData Central adapter (https://fdc.nal.usda.gov/api-guide).

FDC reports nutrients per 100 g for Foundation / SR Legacy foods and per 100 g *or
100 ml* for branded foods. Branded foods measured in millilitres are skipped: without a
density they cannot be converted to this app's canonical per-100-g values.
"""

import httpx

from fitness.errors import ProviderUnavailableError
from fitness.integrations.food_data.provider import FoodCandidate

# FDC nutrient ids. Foundation foods often lack 1008 and carry Atwater energy instead.
_ENERGY_IDS = (1008, 2048, 2047)
_NUTRIENT_IDS = {"protein_g": 1003, "fat_g": 1004, "carbs_g": 1005, "fiber_g": 1079}
_DATA_TYPES = "Foundation,SR Legacy,Branded"


class UsdaFoodDataProvider:
    name = "usda_fdc"

    def __init__(self, api_key: str, base_url: str, client: httpx.Client | None = None):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=10)

    def _request(self, path: str, params: dict) -> dict | None:
        try:
            r = self._client.get(
                f"{self._base_url}{path}", params={**params, "api_key": self._api_key}
            )
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"USDA FoodData Central unreachable: {e}") from e
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ProviderUnavailableError(f"USDA FoodData Central returned {r.status_code}")
        return r.json()

    def search(self, query: str, limit: int = 10) -> list[FoodCandidate]:
        data = self._request(
            "/foods/search", {"query": query, "pageSize": limit, "dataType": _DATA_TYPES}
        )
        candidates = []
        for food in (data or {}).get("foods", []):
            amounts = {n.get("nutrientId"): n.get("value") for n in food.get("foodNutrients", [])}
            if (c := _candidate(food, amounts)) is not None:
                candidates.append(c)
        return candidates

    def get(self, external_id: str) -> FoodCandidate | None:
        if not external_id.isdigit():
            return None
        food = self._request(f"/food/{external_id}", {})
        if food is None:
            return None
        amounts = {
            n.get("nutrient", {}).get("id"): n.get("amount") for n in food.get("foodNutrients", [])
        }
        candidate = _candidate(food, amounts)
        if candidate is None:
            return None
        for portion in food.get("foodPortions", []):
            grams = portion.get("gramWeight")
            label = portion.get("portionDescription") or " ".join(
                str(p)
                for p in (_num(portion.get("amount")), portion.get("modifier"))
                if p not in (None, "")
            )
            if grams and label:
                candidate.servings.append({"label": label, "grams": grams})
        return candidate


def _num(x):
    return int(x) if isinstance(x, float) and x.is_integer() else x


def _candidate(food: dict, amounts: dict) -> FoodCandidate | None:
    unit = (food.get("servingSizeUnit") or "").lower()
    branded = food.get("dataType") == "Branded"
    if branded and unit not in ("g", "grm"):
        return None
    candidate = FoodCandidate(
        provider=UsdaFoodDataProvider.name,
        external_id=str(food["fdcId"]),
        name=food.get("description", "").strip(),
        brand=food.get("brandName") or food.get("brandOwner"),
        kcal=next((amounts[i] for i in _ENERGY_IDS if amounts.get(i) is not None), None),
        **{field: amounts.get(i) for field, i in _NUTRIENT_IDS.items()},
    )
    if branded and food.get("servingSize"):
        label = food.get("householdServingFullText") or f"{_num(food['servingSize'])} g"
        candidate.servings.append({"label": label, "grams": food["servingSize"]})
    return candidate
