import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ToolInfo(BaseModel):
    name: str
    description: str
    kind: Literal["read", "write"]
    # read: no approval involved. auto: runs immediately. approval: waits for the user.
    policy: Literal["read", "auto", "approval"]
    configurable: bool


class PolicyIn(BaseModel):
    policy: Literal["auto", "approval"]


class WorkflowOut(BaseModel):
    name: str
    description: str
    tools: list[str]


class SessionCreate(BaseModel):
    workflow: str = "coach"
    title: str | None = Field(default=None, max_length=200)


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workflow: str
    title: str | None
    created_at: datetime
    updated_at: datetime


class ActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID | None
    run_id: uuid.UUID | None
    tool_name: str
    arguments: dict
    summary: str
    preview: Any | None  # what the action would produce, computed without saving
    policy: str
    status: str
    result: Any | None
    error: str | None
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None


class ToolStep(BaseModel):
    tool: str
    arguments: dict | None
    ok: bool
    result: Any | None = None
    error: Any | None = None


class RunIn(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)


class RunOut(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    status: str  # running | completed | failed
    error: str | None
    model: str | None
    message: str  # what the user said
    reply: str | None  # the agent's final answer
    steps: list[ToolStep]
    actions: list[ActionOut]  # writes proposed or made during this run
    input_tokens: int | None
    output_tokens: int | None
    started_at: datetime
    finished_at: datetime | None


class SessionDetail(SessionOut):
    runs: list[RunOut]
