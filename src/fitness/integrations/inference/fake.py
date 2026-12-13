from collections.abc import Callable

from fitness.integrations.inference.provider import AssistantTurn


class FakeInferenceProvider:
    """Deterministic stand-in for tests and offline development.

    Each script entry answers one `complete` call: an AssistantTurn, an exception to
    raise, or a function of the messages returning either.
    """

    def __init__(self, script: list[AssistantTurn | Exception | Callable]):
        self._script = list(script)
        self.calls: list[dict] = []  # what the runtime sent, for assertions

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
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "model": model,
                "conversation_id": conversation_id,
                "require_tool": require_tool,
                "max_output_tokens": max_output_tokens,
                "think": think,
            }
        )
        if not self._script:
            return AssistantTurn(content="(script exhausted)")
        step = self._script.pop(0)
        if callable(step):
            step = step(messages)
        if isinstance(step, Exception):
            raise step
        return step
