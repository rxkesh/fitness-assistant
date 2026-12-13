"""Typed tools: the only way the agent touches the application.

A tool is an existing domain service plus a pydantic argument model and a policy:
- read:     runs immediately, changes nothing.
- auto:     a low-stakes write that runs immediately but is recorded as an action.
- approval: becomes a proposed action and runs only when the user approves it.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

from fitness.errors import DomainError
from fitness.integrations.inference.schema import tool_parameters

Policy = Literal["read", "auto", "approval"]
MAX_RANGE_DAYS = 366


@dataclass(frozen=True)
class ToolContext:
    db: Session
    user_id: uuid.UUID
    food_providers: dict = field(default_factory=dict)
    calendar: Any = None  # CalendarProvider | None: the user's other commitments
    session_id: uuid.UUID | None = None  # the conversation this tool call belongs to
    inference: Any = None  # InferenceProvider | None: for tools that draft with a model
    # Set only when an action really executes; makes re-execution a no-op, not a duplicate.
    idempotency_key: str | None = None
    # True only while executing an action the user personally approved.
    user_approved: bool = False


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    handler: Callable[[ToolContext, Any], Any]
    policy: Policy = "read"
    # Whether the user may switch this write tool between approval and auto.
    configurable: bool = False
    summarize: Callable[[Any], str] | None = None

    def spec(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": tool_parameters(self.args),
        }

    def summary(self, args: BaseModel) -> str:
        return self.summarize(args) if self.summarize else self.name.replace("_", " ")


REGISTRY: dict[str, Tool] = {}


def tool(
    name: str,
    description: str,
    args: type[BaseModel],
    *,
    policy: Policy = "read",
    configurable: bool = False,
    summarize: Callable[[Any], str] | None = None,
):
    def register(handler):
        assert name not in REGISTRY, name
        REGISTRY[name] = Tool(name, description, args, handler, policy, configurable, summarize)
        return handler

    return register


class NoArgs(BaseModel):
    pass


class DateRange(BaseModel):
    start: date
    end: date


def check_range(start: date, end: date) -> None:
    if end < start:
        raise DomainError("end must not be before start")
    if (end - start).days >= MAX_RANGE_DAYS:
        raise DomainError(f"range may span at most {MAX_RANGE_DAYS} days")


def dump(value: Any) -> Any:
    """Pydantic models (and lists of them) to plain JSON data."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [dump(v) for v in value]
    return value
