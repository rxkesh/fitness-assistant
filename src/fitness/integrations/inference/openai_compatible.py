"""Adapter for any OpenAI-compatible `/chat/completions` endpoint (llama.cpp server,
vLLM, the R2P gateway, hosted APIs)."""

import json
import ssl
import time

import httpx

from fitness.errors import ProviderUnavailableError
from fitness.integrations.inference.provider import AssistantTurn, ToolCall

# Statuses worth one more try when the server says how long to wait.
_RETRYABLE = {429, 503}
_MAX_RETRY_WAIT_SECONDS = 15.0


class OpenAICompatibleProvider:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        client: httpx.Client | None = None,
        ca_file: str | None = None,
        max_output_tokens: int | None = None,
        load_on_demand: bool = False,
    ):
        self._max_output_tokens = max_output_tokens
        self._load_on_demand = load_on_demand
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(
            # 600 s also covers an on-demand load (R2P waits for the model before
            # answering), and matches what R2P's front allows.
            timeout=httpx.Timeout(600, connect=10),
            # A private CA (R2P's household root) instead of the public bundle.
            verify=ssl.create_default_context(cafile=ca_file) if ca_file else True,
        )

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
        headers = dict(self._headers)
        if conversation_id:
            headers["X-R2P-Context"] = conversation_id  # ignored by other servers
        if self._load_on_demand:
            # R2P (API 0.24.0+): load the model for this request if it is stopped. It
            # never unloads another model to make room. Ignored by other servers.
            headers["X-R2P-Load"] = "on-demand"
        r = self._post(body, headers)
        if r.status_code in _RETRYABLE:
            wait = _retry_after(r)
            if wait is not None and wait <= _MAX_RETRY_WAIT_SECONDS:
                time.sleep(wait)
                r = self._post(body, headers)
        if r.status_code != 200:
            raise ProviderUnavailableError(
                _describe_failure(r, body["model"], self._load_on_demand)
            )
        try:
            data = r.json()
        except ValueError as e:
            raise ProviderUnavailableError("inference endpoint returned a malformed reply") from e
        return parse_reply(data)

    def _post(self, body: dict, headers: dict) -> httpx.Response:
        try:
            return self._client.post(self._url, json=body, headers=headers)
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"inference endpoint unreachable: {e}") from e


def request_body(
    model: str,
    messages: list[dict],
    tools: list[dict],
    require_tool: bool,
    max_output_tokens: int | None,
    think: bool | None,
) -> dict:
    """The OpenAI chat body for one call (no `stream`)."""
    body: dict = {"model": model, "messages": [_wire(m) for m in messages]}
    if max_output_tokens:
        body["max_tokens"] = max_output_tokens
    if tools:
        body["tools"] = [{"type": "function", "function": t} for t in tools]
        if require_tool:
            body["tool_choice"] = "required"
    if think is not None:
        # llama.cpp and vLLM pass this to the chat template; others ignore it.
        kwargs: dict = {"enable_thinking": think}
        if not think:
            # The same switch for Inkling, whose template reads only this one (0.9 unless
            # told). It still thinks a little at "none". Templates ignore names they do
            # not know.
            kwargs["reasoning_effort"] = "none"
        body["chat_template_kwargs"] = kwargs
    return body


def parse_reply(data: dict) -> AssistantTurn:
    """An OpenAI chat completion as the runtime's AssistantTurn."""
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as e:
        raise ProviderUnavailableError("inference endpoint returned a malformed reply") from e
    calls = []
    for i, call in enumerate(message.get("tool_calls") or []):
        fn = call.get("function") or {}
        raw = fn.get("arguments")
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            parsed = None
        calls.append(
            ToolCall(
                id=call.get("id") or f"call_{i}",
                name=fn.get("name") or "",
                arguments=parsed if isinstance(parsed, dict) else None,
                raw_arguments=raw if isinstance(raw, str) else json.dumps(raw),
            )
        )
    usage = data.get("usage") or {}
    return AssistantTurn(
        content=message.get("content"),
        tool_calls=calls,
        model=data.get("model"),
        input_tokens=usage.get("prompt_tokens"),
        output_tokens=usage.get("completion_tokens"),
    )


def _retry_after(r: httpx.Response) -> float | None:
    try:
        return max(0.0, float(r.headers["retry-after"]))
    except KeyError, ValueError:
        return None


def _describe_failure(r: httpx.Response, model: str, load_on_demand: bool = False) -> str:
    """Turn an OpenAI-shaped error body into one line a person can act on."""
    try:
        error = r.json()["error"]
        code, message = error.get("code"), error.get("message")
    except ValueError, KeyError, TypeError, AttributeError:
        return f"inference endpoint returned {r.status_code}: {r.text[:300]}"
    return describe_failure(r.status_code, code, message, model, load_on_demand)


def describe_failure(
    status: int, code: str | None, message: str | None, model: str, load_on_demand: bool
) -> str:
    """One line a person can act on, for an inference server's error code."""
    explained = {
        "model_not_loaded": (
            f"model '{model}' is not loaded on the inference server; load it there first"
            + ("" if load_on_demand else ", or set FITNESS_INFERENCE_LOAD_ON_DEMAND=true")
        ),
        "model_without_vision": (
            f"model '{model}' cannot see images; set FITNESS_INFERENCE_VISION_MODEL to one that can"
        ),
        "authentication_required": (
            "the inference server rejected the API token (expired or revoked)"
        ),
        # The on-demand codes (R2P API 0.24.0). The server's message is kept: it says
        # how much memory or who holds it.
        "model_capacity_unavailable": (
            f"model '{model}' is not loaded and there is no room on the GPU to load it "
            "without unloading someone else's model; free one on R2P's Models & GPU page "
            f"or try again later ({message})"
        ),
        "insufficient_vram": f"model '{model}' is larger than the GPU ({message})",
        "fit_unknown": (
            f"model '{model}' is not loaded, and the server cannot tell whether it fits, "
            "so it will not load it on demand; load it on R2P's Models & GPU page"
        ),
        "model_load_failed": (
            f"model '{model}' failed to load on the inference server ({message})"
        ),
        "model_load_timeout": f"model '{model}' took too long to load; try again shortly",
    }
    if code == "permission_denied" and load_on_demand:
        return (
            f"model '{model}' is not loaded, and this backend's inference account may not "
            f"load models ({message})"
        )
    if code in explained:
        return explained[code]
    return f"inference endpoint returned {status} {code}: {message}"


def _wire(message: dict) -> dict:
    if isinstance(message.get("content"), list):
        return {**message, "content": [_wire_part(p) for p in message["content"]]}
    if message["role"] != "assistant" or not message.get("tool_calls"):
        return message
    return {
        "role": "assistant",
        "content": message.get("content"),
        "tool_calls": [
            {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": json.dumps(c["arguments"] or {})},
            }
            for c in message["tool_calls"]
        ],
    }


def _wire_part(part: dict) -> dict:
    if part["type"] != "image":
        return part
    url = f"data:{part['media_type']};base64,{part['data']}"
    return {"type": "image_url", "image_url": {"url": url}}
