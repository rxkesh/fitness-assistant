"""Provider-neutral chat-with-tools contract.

The agent runtime speaks only these types. Whether the model behind it is llama.cpp via
R2P, a remote API or a scripted fake is an adapter concern.

Messages are plain dicts:
    {"role": "system" | "user", "content": str}
    {"role": "assistant", "content": str | None, "tool_calls": [{"id", "name", "arguments"}]}
    {"role": "tool", "tool_call_id": str, "content": str}
A user message's content may instead be a list of parts, to include pictures:
    {"type": "text", "text": str}
    {"type": "image", "media_type": "image/jpeg", "data": <base64 str>}
Tool specs are {"name", "description", "parameters": <JSON Schema>}.
"""

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    # None when the model emitted arguments that were not a JSON object.
    arguments: dict | None
    raw_arguments: str | None = None


@dataclass
class AssistantTurn:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class InferenceProvider(Protocol):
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
        """`max_output_tokens` lowers the reply ceiling for this call.
        `think=False` asks a reasoning model to answer without deliberating first, for
        long structured output where the deliberation would use up the reply.
        `require_tool` asks for a tool call rather than prose (structured output).
        `conversation_id` names the conversation so a backend that can keep its
        prompt cache warm between calls (R2P does) knows which one this is."""
        ...
