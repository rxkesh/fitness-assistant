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
    ):
        self._max_output_tokens = max_output_tokens
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(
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
        body: dict = {"model": model or self._model, "messages": [_wire(m) for m in messages]}
        limit = max_output_tokens or self._max_output_tokens
        if limit:
            body["max_tokens"] = limit
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
            if require_tool:
                body["tool_choice"] = "required"
        if think is not None:
            # llama.cpp and vLLM pass this to the chat template; others ignore it.
            body["chat_template_kwargs"] = {"enable_thinking": think}
        headers = dict(self._headers)
        if conversation_id:
            headers["X-R2P-Context"] = conversation_id  # ignored by other servers
        r = self._post(body, headers)
        if r.status_code in _RETRYABLE:
            wait = _retry_after(r)
            if wait is not None and wait <= _MAX_RETRY_WAIT_SECONDS:
                time.sleep(wait)
                r = self._post(body, headers)
        if r.status_code != 200:
            raise ProviderUnavailableError(_describe_failure(r, body["model"]))
        try:
            data = r.json()
            message = data["choices"][0]["message"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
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

    def _post(self, body: dict, headers: dict) -> httpx.Response:
        try:
            return self._client.post(self._url, json=body, headers=headers)
        except httpx.HTTPError as e:
            raise ProviderUnavailableError(f"inference endpoint unreachable: {e}") from e


def _retry_after(r: httpx.Response) -> float | None:
    try:
        return max(0.0, float(r.headers["retry-after"]))
    except KeyError, ValueError:
        return None


def _describe_failure(r: httpx.Response, model: str) -> str:
    """Turn an OpenAI-shaped error body into one line a person can act on."""
    try:
        error = r.json()["error"]
        code, message = error.get("code"), error.get("message")
    except ValueError, KeyError, TypeError, AttributeError:
        return f"inference endpoint returned {r.status_code}: {r.text[:300]}"
    if code == "model_not_loaded":
        # R2P never loads a model for a request; that is the operator's explicit action.
        return f"model '{model}' is not loaded on the inference server; load it there first"
    if code == "model_without_vision":
        return (
            f"model '{model}' cannot see images; set FITNESS_INFERENCE_VISION_MODEL to one that can"
        )
    if code == "authentication_required":
        return "the inference server rejected the API token (expired or revoked)"
    return f"inference endpoint returned {r.status_code} {code}: {message}"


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
