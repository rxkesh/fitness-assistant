from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class FoodCandidate:
    """A provider's food, normalised to this app's shape: nutrients per 100 g, None = unknown."""

    provider: str
    external_id: str
    name: str
    brand: str | None = None
    kcal: float | None = None
    protein_g: float | None = None
    carbs_g: float | None = None
    fat_g: float | None = None
    fiber_g: float | None = None
    servings: list[dict] = field(default_factory=list)  # [{label, grams}]


class FoodDataProvider(Protocol):
    name: str

    def search(self, query: str, limit: int = 10) -> list[FoodCandidate]: ...

    def get(self, external_id: str) -> FoodCandidate | None: ...
