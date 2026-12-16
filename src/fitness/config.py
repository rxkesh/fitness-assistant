from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FITNESS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://fitness@127.0.0.1:54329/fitness"

    # "dev": every request is the single seeded local user. Only safe on loopback.
    # Further modes (e.g. trusted R2P identity assertions) plug in via IdentityProvider.
    auth_mode: Literal["dev"] = "dev"

    # Any OpenAI-compatible chat endpoint, e.g. http://localhost:8080/v1 for llama.cpp.
    # The agent is unavailable (503) until both are set; everything else works without.
    inference_base_url: str | None = None
    inference_model: str | None = None
    inference_api_key: str | None = None
    # PEM file of a private root CA to trust instead of the public bundle (R2P's root).
    inference_ca_file: str | None = None
    agent_max_steps: int = 8
    # Ceiling on one model reply (reasoning included). Stops a model that fails to stop.
    inference_max_output_tokens: int = 8192
    # A model that can see images, for meal photos. Unset: photo ingestion is unavailable.
    inference_vision_model: str | None = None
    # R2P (API 0.24.0+): when a request a person made finds its model stopped, ask the
    # server to load it (X-R2P-Load: on-demand) instead of failing. Needs an account
    # that may load models. R2P never unloads another model for it. Background checks
    # never load. Other servers ignore it.
    inference_load_on_demand: bool = False
    agent_action_ttl_days: int = 7

    # The user's other calendar: an .ics feed URL (may contain a secret token) or a file
    # path. Used to avoid scheduling over existing commitments. Unset: not checked.
    calendar_ics_url: str | None = None
    calendar_cache_seconds: float = 300

    # How often the API process runs the proactive checks (briefings, reminders,
    # reviews). 0 switches the built-in scheduler off; run `python -m fitness.proactive`
    # from cron instead, or not at all.
    proactive_interval_seconds: float = 300

    # When set, every /v1 request must carry "Authorization: Bearer <this>". Required
    # before listening on anything but loopback: in dev auth mode whoever can reach the
    # API is the user. A stopgap until R2P identity replaces it.
    api_token: str | None = None

    # HTTPS for `python -m fitness.serve`: the server's certificate (full chain, PEM)
    # and its private key. Both or neither. The certificate should name every address
    # clients use, including 127.0.0.1 for the bundled scripts.
    tls_cert_file: str | None = None
    tls_key_file: str | None = None
    # Root the bundled scripts trust for this API's certificate, when it is not in the
    # system store (e.g. the household root). Unset: the system store.
    tls_ca_file: str | None = None

    # Browser origins allowed to call the API, comma-separated, for a web front end
    # served from somewhere else (e.g. "http://localhost:5173"). Empty: same-origin only.
    cors_origins: str = ""

    usda_api_key: str | None = None
    usda_base_url: str = "https://api.nal.usda.gov/fdc/v1"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def client_headers() -> dict[str, str]:
    """Headers the bundled scripts send so they keep working when an API token is set."""
    token = get_settings().api_token
    return {"Authorization": f"Bearer {token}"} if token else {}


def default_api_url() -> str:
    """Where the bundled scripts find the API on this machine."""
    scheme = "https" if get_settings().tls_cert_file else "http"
    return f"{scheme}://127.0.0.1:8000"


def client_verify() -> str | bool:
    """What the bundled scripts trust for the API's certificate."""
    return get_settings().tls_ca_file or True
