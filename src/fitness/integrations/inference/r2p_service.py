"""Model calls as the person they are for, with fitness's own service token (R2P API
0.41.0, its ADR 0016).

Every call carries `X-R2P-On-Behalf-Of: <the person's R2P id>`, so R2P counts the
usage against that person and applies their limits. A model is loaded on demand only
while answering a request that person made: R2P marks their request to fitness
(`X-R2P-Request-Mark`), and the load is allowed only with that mark and only within
their own permission to load models. Background work has no mark and loads nothing.
"""

import ssl
from functools import lru_cache

from r2p_app import PermissionDenied, R2PClient, R2PError

from fitness.errors import DomainError, ProviderUnavailableError
from fitness.integrations.inference.openai_compatible import (
    describe_failure,
    parse_reply,
    request_body,
)
from fitness.integrations.inference.provider import AssistantTurn


class SignInRequiredError(DomainError):
    """R2P will not let fitness use models for this person: they hold no live token of
    the fitness app (signed in only on the web page, or the app's token expired or was
    revoked). Signing in to the app again restores it."""

    status = 403
    code = "r2p_sign_in_required"


class R2PServiceProvider:
    def __init__(
        self,
        client: R2PClient,
        model: str,
        max_output_tokens: int | None = None,
        load_on_demand: bool = False,
    ):
        """`client` is already `acting_for` the person. `load_on_demand` is honoured by
        R2P only with the person's request mark, which `client` carries."""
        self._client = client
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._load_on_demand = load_on_demand

    def complete(
        self,
        messages: list[dict],
        tools: list[dict],
        model: str | None = None,
        conversation_id: str | None = None,
        require_tool: bool = False,
        max_output_tokens: int | None = None,
        think: bool | None = None,
    ) -> AssistantTurn:
        body = request_body(
            model or self._model,
            messages,
            tools,
            require_tool,
            max_output_tokens or self._max_output_tokens,
            think,
        )
        name = body.pop("model")
        try:
            completion = self._client.chat_completion(
                name,
                body.pop("messages"),
                context=conversation_id,
                load_on_demand=self._load_on_demand,
                # A model call is costly: one answer, not a second one on a retry.
                retry=False,
                **body,
            )
        except PermissionDenied as error:
            if error.code == "person_not_signed_in":
                raise SignInRequiredError(
                    "sign in to the fitness app again (R2P's device sign-in) so it may use "
                    "models for you; a sign-in on R2P's web page alone is not enough"
                ) from None
            raise ProviderUnavailableError(_explain(error, name, self._load_on_demand)) from None
        except R2PError as error:
            raise ProviderUnavailableError(_explain(error, name, self._load_on_demand)) from None
        return parse_reply(dict(completion.body))


def _explain(error: R2PError, model: str, load_on_demand: bool) -> str:
    if error.status == 0:
        return f"inference endpoint unreachable: {error.code}"
    return describe_failure(error.status, error.code, error.message, model, load_on_demand)


@lru_cache(maxsize=4)
def service_client(base_url: str, token: str, ca_file: str | None) -> R2PClient:
    """One client per process for fitness's service token: `acting_for` shares its
    connection pool. Cached on the settings that build it."""
    verify: ssl.SSLContext | bool = ssl.create_default_context(cafile=ca_file) if ca_file else True
    # 600 s also covers an on-demand load (R2P waits for the model before answering).
    return R2PClient(base_url, token=token, verify=verify, timeout=600, user_agent="fitness")


def gateway_base(inference_base_url: str) -> str:
    """R2P's client works from the Gateway's origin; INFERENCE_BASE_URL names its /v1."""
    base = inference_base_url.rstrip("/")
    return base.removesuffix("/v1")
