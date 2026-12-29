import re
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FITNESS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://fitness@127.0.0.1:54329/fitness"

    # "dev": every request is the single seeded local user. Only safe on loopback.
    # "r2p": behind the R2P Gateway, which signs people in and names them in its
    # X-R2P-* headers (records are kept under X-R2P-User-Id). Served only on a unix
    # socket the R2P edge alone may open (`socket_path` below, or
    # `python -m fitness.serve --uds PATH`); a request over TCP is refused.
    auth_mode: Literal["dev", "r2p"] = "dev"

    # R2P mode: the unix socket to serve on. Behind R2P it is
    # /run/r2p-svc/fitness/http.sock, whose folder R2P makes (`scripts.site service`).
    # `--uds` overrides it. Set in .env, the boot service needs no other change to
    # switch modes.
    socket_path: str | None = None

    # The path the API is served under, for the links it returns. Behind R2P:
    # "/apps/fitness" (the Gateway strips it before forwarding). Empty: the root.
    root_path: str = ""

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
    # R2P (API 0.41.0, its ADR 0016): fitness's own service token. Set, and in R2P mode,
    # every model call goes as the person it is for (X-R2P-On-Behalf-Of): their usage,
    # their limits, their right to load models. INFERENCE_API_KEY is then unused. Unset:
    # every call uses INFERENCE_API_KEY, as before. A secret: never logged.
    inference_service_token: SecretStr | None = None
    # The same token in a file instead, which wins when set: R2P's `scripts.site app-key
    # fitness` puts it there, a new one is taken up without a restart, and fitness renews
    # it itself (R2P API 0.47.0), keeping the next one beside it.
    inference_service_token_file: str | None = None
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

    # Where the bundled scripts (scripts/chat.py, meal.py, plan.py) reach the API.
    # Unset: this host's port 8000, as `make run-lan` serves it (dev mode). Behind R2P:
    # the Gateway's address, e.g. "https://r2p-shamu.local/apps/fitness", with a token
    # from `python scripts/signin.py` in `client_token_file`.
    client_url: str | None = None
    # A token for the bundled scripts, bound to the fitness app, written by
    # scripts/signin.py (mode 600; .dev/ is not tracked). Used in R2P mode, or in dev
    # mode when api_token is unset; either way, sent over https only.
    client_token_file: str = ".dev/client-token"
    # Root the bundled scripts trust for `client_url`'s certificate, when it is not in
    # the system store: behind R2P, its browser root. Unset: tls_ca_file, then the store.
    client_ca_file: str | None = None

    # Browser origins allowed to call the API, comma-separated, for a web front end
    # served from somewhere else (e.g. "http://localhost:5173"). Empty: same-origin only.
    cors_origins: str = ""

    usda_api_key: str | None = None
    usda_base_url: str = "https://api.nal.usda.gov/fdc/v1"

    @field_validator("root_path")
    @classmethod
    def _root_path(cls, value: str) -> str:
        if value and not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", value):
            raise ValueError('a path such as "/apps/fitness": a leading slash, no trailing one')
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()


def client_token() -> str | None:
    """The bearer token the bundled scripts send: the shared API token in dev mode,
    else the one scripts/signin.py saved. Never printed."""
    settings = get_settings()
    # R2P mode ignores the shared token (see app.py): never send it to the Gateway.
    if settings.auth_mode == "dev" and settings.api_token:
        return settings.api_token
    return _saved_token()


def _saved_token() -> str | None:
    try:
        with open(get_settings().client_token_file) as f:
            return f.read().strip() or None
    except FileNotFoundError:
        return None


def client_headers(url: str) -> dict[str, str]:
    """Headers the bundled scripts send to `url`: their bearer token, if they have one.

    The token from scripts/signin.py is an R2P token: it goes over https only."""
    token = client_token()
    if not token:
        return {}
    if token == _saved_token() and urlsplit(url).scheme != "https":
        raise SystemExit(f"refusing to send the R2P sign-in token over plain http: {url}")
    return {"Authorization": f"Bearer {token}"}


def default_api_url() -> str:
    """Where the bundled scripts find the API."""
    settings = get_settings()
    if settings.client_url:
        if urlsplit(settings.client_url).scheme != "https":
            raise SystemExit(f"FITNESS_CLIENT_URL must be https: {settings.client_url}")
        return settings.client_url.rstrip("/")
    if settings.auth_mode == "r2p":
        raise SystemExit(
            "fitness runs behind R2P: set FITNESS_CLIENT_URL (e.g. "
            "https://r2p-shamu.local/apps/fitness) and run `python scripts/signin.py`"
        )
    scheme = "https" if settings.tls_cert_file else "http"
    return f"{scheme}://127.0.0.1:8000"


def client_verify() -> str | bool:
    """What the bundled scripts trust for the API's certificate."""
    settings = get_settings()
    return settings.client_ca_file or settings.tls_ca_file or True
