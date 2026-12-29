from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Request
from r2p_app import IdentityMissing, R2PClient, ServiceKey, identity_from_scope

from fitness.config import Settings, get_settings
from fitness.errors import ProviderUnavailableError, UnauthorizedError
from fitness.identity.models import User
from fitness.integrations.inference.openai_compatible import OpenAICompatibleProvider
from fitness.integrations.inference.provider import InferenceProvider
from fitness.integrations.inference.r2p_service import (
    R2PServiceProvider,
    gateway_base,
    service_client,
)


def get_inference_provider(request: Request) -> InferenceProvider | None:
    """The provider for a request a person made, or None. FastAPI dependency; tests
    override it.

    With fitness's service token (R2P mode), the model is called as that person, and a
    stopped model may be loaded for them (FITNESS_INFERENCE_LOAD_ON_DEMAND) because R2P
    marked this as their request. Without it, the shared INFERENCE_API_KEY, as before."""
    s = get_settings()
    if not _configured(s):
        return None
    if _acts_for_people(s):
        try:
            who = identity_from_scope(request.scope)
        except IdentityMissing:
            raise UnauthorizedError("not signed in through R2P") from None
        # However they signed in: what counts for R2P is that they started Fitness
        # (its Apps page, or allowing the app's sign-in; its ADR 0024 and 0026).
        return _for_person(s, who.user_id, who.request_mark, s.inference_load_on_demand, False)
    return _shared(s, s.inference_load_on_demand)


def get_background_inference_provider(user: User | None = None) -> InferenceProvider | None:
    """For work nobody is waiting on (the proactive checks), for `user`. Never loads a
    model: a scheduled job should not take GPU memory on its own. It uses the model if
    it is already loaded, and otherwise goes without (R2P answers 409 model_not_loaded,
    which the checks treat as no model).

    With the service token, the call is that person's, with no request mark; someone
    who did not sign in through R2P gets None, and R2P refuses the call for someone
    who has not started Fitness, or stopped it."""
    s = get_settings()
    if not _configured(s):
        return None
    if _acts_for_people(s):
        if user is None or user.identity_provider != "r2p":
            return None
        return _for_person(s, user.subject, None, load_on_demand=False, background=True)
    return _shared(s, load_on_demand=False)


def describe_route(s: Settings) -> str:
    """One line for the server's start: how model calls go, with no secret in it."""
    if not _configured(s):
        return "Model features: off (no FITNESS_INFERENCE_BASE_URL or MODEL)."
    try:
        # Only the host: the address could carry a user and password.
        host = urlsplit(s.inference_base_url).hostname or "an address with no host"
    except ValueError:
        host = "an unreadable address"
    if _acts_for_people(s):
        loads = "on a person's request" if s.inference_load_on_demand else "never"
        return (
            f"Model calls: as each person, with fitness's service token, via {host}; "
            f"model {s.inference_model}; loads {loads}."
        )
    key = "one shared key for everyone" if s.inference_api_key else "no key (none set)"
    return f"Model calls: {key}, via {host}; model {s.inference_model}."


def _configured(s: Settings) -> bool:
    return bool(s.inference_base_url and s.inference_model)


def _service_token(s: Settings) -> str | None:
    token = s.inference_service_token
    return token.get_secret_value() or None if token is not None else None


def _acts_for_people(s: Settings) -> bool:
    return s.auth_mode == "r2p" and bool(s.inference_service_token_file or _service_token(s))


@lru_cache(maxsize=4)
def _key(path: str, base_url: str, ca_file: str | None) -> ServiceKey:
    return ServiceKey(Path(path), lambda token: service_client(base_url, token, ca_file))


def service_key() -> ServiceKey | None:
    """The token fitness keeps in a file and renews, or None: it has none like that."""
    s = get_settings()
    if s.auth_mode != "r2p" or not s.inference_service_token_file or not s.inference_base_url:
        return None
    return _key(
        s.inference_service_token_file, gateway_base(s.inference_base_url), s.inference_ca_file
    )


def _client(s: Settings) -> R2PClient:
    key = service_key()
    if key is None:
        return service_client(
            gateway_base(s.inference_base_url), _service_token(s), s.inference_ca_file
        )
    try:
        client = key.client()
    except OSError as error:
        raise ProviderUnavailableError(
            f"fitness's service token cannot be read: {type(error).__name__}"
        ) from None
    if client is None:
        raise ProviderUnavailableError(
            "fitness has no service token yet: the operator runs R2P's "
            "`python -m scripts.site app-key fitness`"
        )
    return client


def _for_person(
    s: Settings, person: str, mark: str | None, load_on_demand: bool, background: bool
) -> InferenceProvider:
    # The token is looked at for each call, not here: work that needs no model must go on
    # when it is missing, and a long run must follow a renewal, which ends the one before.
    return R2PServiceProvider(
        lambda: _client(s).acting_for(person, request_mark=mark),
        s.inference_model,
        max_output_tokens=s.inference_max_output_tokens,
        # R2P loads only with the person's mark; without one, asking would be refused.
        load_on_demand=load_on_demand and mark is not None,
        background=background,
        unmarked=load_on_demand and mark is None,
    )


def _shared(s: Settings, load_on_demand: bool) -> InferenceProvider:
    return OpenAICompatibleProvider(
        s.inference_base_url,
        s.inference_model,
        s.inference_api_key,
        ca_file=s.inference_ca_file,
        max_output_tokens=s.inference_max_output_tokens,
        load_on_demand=load_on_demand,
    )
