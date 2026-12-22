"""Model calls as the person they are for, with fitness's own service token (R2P API
0.41.0, its ADR 0016).

Every call carries `X-R2P-On-Behalf-Of: <the person's R2P id>`, so R2P counts the
usage against that person and applies their limits. A model is loaded on demand only
while answering a request that person made: R2P marks their request to fitness
(`X-R2P-Request-Mark`), and the load is allowed only with that mark and only within
their own permission to load models. Background work has no mark and loads nothing.

The mark lasts a few minutes (300 s), and R2P checks it on every call that asks for a
load, loaded model or not. One agent run can outlast it, so a load is asked for only
until a call to that model succeeds; and a load refused (an expired mark, a person who
may not load) is tried once more without one, which works whenever the model is
already loaded.
"""

import ssl
import time
from collections.abc import Callable
from functools import lru_cache
from urllib.parse import urlsplit

from r2p_app import PermissionDenied, R2PClient, R2PError

from fitness.errors import ProviderUnavailableError
from fitness.integrations.inference.openai_compatible import (
    describe_failure,
    parse_reply,
    request_body,
)
from fitness.integrations.inference.provider import AssistantTurn

# Statuses worth one more try when the server says how long to wait (as the shared
# provider does). Nothing was generated, so it costs nothing twice.
_RETRYABLE = {429, 503}
_MAX_RETRY_WAIT_SECONDS = 15.0


class SignInRequiredError(ProviderUnavailableError):
    """R2P will not let fitness use models for this person: they hold no live token of
    the fitness app (signed in only on the web page, or the app's token expired or was
    revoked). Signing in to the app again restores it. A ProviderUnavailableError, so
    an agent run records it as its failure and still finishes."""

    status = 403
    code = "r2p_sign_in_required"


class SignInFirst:
    """For someone R2P would refuse every call for: answers each call with the sign-in
    error, without asking R2P. Routes that work without a model still work."""

    def __init__(self, message: str):
        self._message = message

    def complete(self, *args, **kwargs) -> AssistantTurn:
        raise SignInRequiredError(self._message)


class R2PServiceProvider:
    def __init__(
        self,
        client: R2PClient,
        model: str,
        max_output_tokens: int | None = None,
        load_on_demand: bool = False,
        *,
        background: bool = False,
        unmarked: bool = False,
        sleep: Callable[[float], None] | None = None,
    ):
        """`client` is already `acting_for` the person. `load_on_demand`: ask R2P to
        load a stopped model, which it allows only with the person's request mark
        (`client` carries it). `background`: work nobody started, which never loads.
        `unmarked`: loading was wanted but R2P sent no mark (an older Gateway)."""
        self._client = client
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._load_on_demand = load_on_demand
        self._background = background
        self._unmarked = unmarked
        self._sleep = sleep
        # Models a call has succeeded on: loaded, so later calls ask for no load.
        self._ready: set[str] = set()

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
        chat = body.pop("messages")
        load = self._load_on_demand and name not in self._ready
        # At most one of each: a refused load tried without it, and a model unloaded
        # mid-run (after a call to it worked) loaded once more. Neither repeats.
        dropped_load = reloaded = False
        while True:
            try:
                completion = self._call(name, chat, conversation_id, load, body)
                break
            except PermissionDenied as error:
                if error.code == "person_not_signed_in":
                    raise SignInRequiredError(
                        "sign in to the fitness app again (R2P's device sign-in) so it may "
                        "use models for you; a sign-in on R2P's web page alone is not enough"
                    ) from None
                if load and error.code == "permission_denied" and not dropped_load:
                    # The load was refused: the mark expired during a long run, or this
                    # person may not load. The model may well be loaded; ask without.
                    load, dropped_load = False, True
                    continue
                raise ProviderUnavailableError(self._explain(error, name, load)) from None
            except R2PError as error:
                if (
                    error.code == "model_not_loaded"
                    and not load
                    and self._load_on_demand
                    and name in self._ready
                    and not reloaded
                ):
                    # It answered earlier in this run and was unloaded since: load it
                    # again for this request, once.
                    self._ready.discard(name)
                    load, reloaded = True, True
                    continue
                raise ProviderUnavailableError(self._explain(error, name, load)) from None
        self._ready.add(name)
        return parse_reply(dict(completion.body))

    def _call(self, name, chat, conversation_id, load, body):
        for attempt in (1, 2):
            try:
                return self._client.chat_completion(
                    name,
                    chat,
                    context=conversation_id,
                    load_on_demand=load,
                    # A model call is costly: no automatic retry once it may have run.
                    retry=False,
                    **body,
                )
            except R2PError as error:
                wait = error.retry_after
                if (
                    attempt == 2
                    or error.status not in _RETRYABLE
                    or wait is None
                    or wait > _MAX_RETRY_WAIT_SECONDS
                ):
                    raise
                (self._sleep or time.sleep)(wait)
        raise AssertionError("unreachable")

    def _explain(self, error: R2PError, model: str, loading: bool) -> str:
        if error.status == 0:
            return f"inference endpoint unreachable: {error.code}"
        if error.code == "model_not_loaded":
            if self._background:
                return (
                    f"model '{model}' is not loaded; background checks never load a model "
                    "and use it once someone has"
                )
            if self._load_on_demand:
                return (
                    f"model '{model}' is not loaded, and R2P would not load it for this "
                    "request: you may not load models, or the request ran too long to "
                    "load for; load it on R2P's Models & GPU page"
                )
            if self._unmarked:
                return (
                    f"model '{model}' is not loaded, and R2P sent no request mark, so it "
                    "cannot be loaded for this request; load it on R2P's Models & GPU page"
                )
        if error.code == "permission_denied" and loading:
            return (
                f"model '{model}' is not loaded, and R2P would not load it for you "
                f"({error.message})"
            )
        return describe_failure(error.status, error.code, error.message, model, loading)


@lru_cache(maxsize=4)
def service_client(base_url: str, token: str, ca_file: str | None) -> R2PClient:
    """One client per process for fitness's service token: `acting_for` shares its
    connection pool. Cached on the settings that build it. https only: the token is
    the app's whole credential."""
    if urlsplit(base_url).scheme != "https":
        raise ProviderUnavailableError(
            "FITNESS_INFERENCE_SERVICE_TOKEN is sent only over https: "
            "FITNESS_INFERENCE_BASE_URL must be an https address"
        )
    verify: ssl.SSLContext | bool = ssl.create_default_context(cafile=ca_file) if ca_file else True
    # 600 s also covers an on-demand load (R2P waits for the model before answering).
    return R2PClient(base_url, token=token, verify=verify, timeout=600, user_agent="fitness")


def gateway_base(inference_base_url: str) -> str:
    """R2P's client works from the Gateway's origin; INFERENCE_BASE_URL names its /v1."""
    base = inference_base_url.rstrip("/")
    return base.removesuffix("/v1")
