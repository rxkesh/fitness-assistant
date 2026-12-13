from fitness.config import get_settings
from fitness.errors import DomainError, ProviderUnavailableError
from fitness.integrations.food_data.provider import FoodDataProvider
from fitness.integrations.food_data.usda import UsdaFoodDataProvider


def get_food_data_providers() -> dict[str, FoodDataProvider]:
    """Configured providers by name. FastAPI dependency; tests override it."""
    settings = get_settings()
    providers: dict[str, FoodDataProvider] = {}
    if settings.usda_api_key:
        providers[UsdaFoodDataProvider.name] = UsdaFoodDataProvider(
            settings.usda_api_key, settings.usda_base_url
        )
    return providers


KNOWN_PROVIDERS = {UsdaFoodDataProvider.name}


def resolve(providers: dict[str, FoodDataProvider], name: str) -> FoodDataProvider:
    if name in providers:
        return providers[name]
    if name in KNOWN_PROVIDERS:
        raise ProviderUnavailableError(f"food data provider '{name}' is not configured")
    raise DomainError(f"unknown food data provider: {name}")
