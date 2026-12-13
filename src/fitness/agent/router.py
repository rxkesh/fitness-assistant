import json
import uuid
from collections.abc import Iterator
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.agent import actions, context, runtime
from fitness.agent.models import AgentRun, AgentSession
from fitness.agent.schemas import (
    ActionOut,
    PolicyIn,
    RunIn,
    RunOut,
    SessionCreate,
    SessionDetail,
    SessionOut,
    ToolInfo,
    WorkflowOut,
)
from fitness.agent.tools import REGISTRY, ToolContext
from fitness.agent.workflows import WORKFLOWS, get_workflow
from fitness.errors import NotFoundError, ProviderUnavailableError
from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session, get_sessionmaker
from fitness.integrations.calendar.registry import get_calendar_provider
from fitness.integrations.food_data.registry import get_food_data_providers
from fitness.integrations.inference.provider import InferenceProvider
from fitness.integrations.inference.registry import get_inference_provider

router = APIRouter(prefix="/v1/agent", tags=["agent"])
actions_router = APIRouter(prefix="/v1/actions", tags=["actions"])

User = Depends(get_current_user_id)
Db = Depends(get_session)
Foods = Depends(get_food_data_providers)
Inference = Depends(get_inference_provider)
Calendar = Depends(get_calendar_provider)

# --- introspection --------------------------------------------------------------------


@router.get("/workflows", response_model=list[WorkflowOut])
def list_workflows():
    return [
        WorkflowOut(name=w.name, description=w.description, tools=[t.name for t in w.toolset()])
        for w in WORKFLOWS.values()
    ]


@router.get("/tools", response_model=list[ToolInfo])
def list_tools(user_id: uuid.UUID = User, db: Session = Db):
    """Every tool the agent has, and whether its writes need the user's approval."""
    out = [
        ToolInfo(
            name=t.name,
            description=t.description,
            kind="read" if t.policy == "read" else "write",
            policy=actions.effective_policy(db, user_id, t),
            configurable=t.configurable,
        )
        for t in REGISTRY.values()
    ]
    db.commit()
    return out


@router.put("/tools/{tool_name}/policy", status_code=204)
def set_tool_policy(tool_name: str, data: PolicyIn, user_id: uuid.UUID = User, db: Session = Db):
    """Let a configurable write tool run without asking ("auto"), or require approval again."""
    actions.set_policy(db, user_id, tool_name, data.policy)
    db.commit()


@router.get("/context")
def get_context(user_id: uuid.UUID = User, db: Session = Db) -> dict:
    """Exactly what the agent is told about the user at the start of every run."""
    out = context.build(db, user_id)
    db.commit()
    return out


# --- sessions -------------------------------------------------------------------------


def _session(db: Session, user_id: uuid.UUID, session_id: uuid.UUID) -> AgentSession:
    session = db.scalar(
        select(AgentSession).where(AgentSession.id == session_id, AgentSession.user_id == user_id)
    )
    if session is None:
        raise NotFoundError("agent session not found")
    return session


@router.post("/sessions", response_model=SessionOut, status_code=201)
def create_session(data: SessionCreate, user_id: uuid.UUID = User, db: Session = Db):
    session = AgentSession(
        user_id=user_id, workflow=get_workflow(data.workflow).name, title=data.title
    )
    db.add(session)
    db.commit()
    return session


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(
    limit: int = Query(default=50, ge=1, le=200), user_id: uuid.UUID = User, db: Session = Db
):
    return db.scalars(
        select(AgentSession)
        .where(AgentSession.user_id == user_id)
        .order_by(AgentSession.updated_at.desc())
        .limit(limit)
    ).all()


@router.get("/sessions/{session_id}", response_model=SessionDetail)
def get_session_detail(session_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """The session with its full transcript: each run's message, tool steps and reply."""
    session = _session(db, user_id, session_id)
    runs = db.scalars(
        select(AgentRun).where(AgentRun.session_id == session.id).order_by(AgentRun.id)
    ).all()
    return SessionDetail(
        **SessionOut.model_validate(session).model_dump(),
        runs=[runtime.run_out(db, r) for r in runs],
    )


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    """Deletes the conversation. Actions it produced remain in the action log."""
    db.delete(_session(db, user_id, session_id))
    db.commit()


# --- runs -----------------------------------------------------------------------------


def _require(provider: InferenceProvider | None) -> InferenceProvider:
    if provider is None:
        raise ProviderUnavailableError("no inference endpoint is configured")
    return provider


@router.post("/sessions/{session_id}/runs", response_model=RunOut)
def run(
    session_id: uuid.UUID,
    data: RunIn,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Inference,
    food_providers: dict = Foods,
    calendar=Calendar,
):
    """Send a message and wait for the agent to finish. A failed run is still returned
    (status "failed"), unless inference itself is unavailable, which is a 503."""
    provider = _require(provider)
    agent_run = runtime.start_run(db, _session(db, user_id, session_id), data.message)
    for _event in runtime.execute_run(db, agent_run, provider, food_providers, calendar):
        pass
    return runtime.run_out(db, agent_run)


@router.post("/sessions/{session_id}/runs/stream")
def run_stream(
    session_id: uuid.UUID,
    data: RunIn,
    user_id: uuid.UUID = User,
    db: Session = Db,
    provider: InferenceProvider | None = Inference,
    food_providers: dict = Foods,
    calendar=Calendar,
):
    """Same as `runs`, as Server-Sent Events: run_started, then message / tool_call /
    tool_result as they happen, then run_finished carrying the full run."""
    provider = _require(provider)
    run_id = runtime.start_run(db, _session(db, user_id, session_id), data.message).id
    db.commit()

    def events() -> Iterator[str]:
        # The request-scoped session may be closed before the stream ends; use our own.
        with get_sessionmaker()() as stream_db:
            agent_run = stream_db.get(AgentRun, run_id)
            for event in runtime.execute_run(
                stream_db, agent_run, provider, food_providers, calendar
            ):
                yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


# --- proposed actions -----------------------------------------------------------------

ActionStatus = Literal[
    "proposed", "executing", "completed", "failed", "rejected", "expired", "withdrawn"
]


@actions_router.get("", response_model=list[ActionOut])
def list_actions(
    status: ActionStatus | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    user_id: uuid.UUID = User,
    db: Session = Db,
):
    """The log of everything the agent did or asked to do, newest first."""
    actions.expire_due(db, user_id)
    db.commit()
    return actions.list_actions(db, user_id, status=status, limit=limit)


@actions_router.get("/{action_id}", response_model=ActionOut)
def get_action(action_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    actions.expire_due(db, user_id)
    db.commit()
    return actions.get(db, user_id, action_id)


@actions_router.post("/{action_id}/approve", response_model=ActionOut)
def approve_action(
    action_id: uuid.UUID,
    user_id: uuid.UUID = User,
    db: Session = Db,
    food_providers: dict = Foods,
    calendar=Calendar,
):
    """Approve and execute. The response's status is "completed" or "failed"."""
    actions.expire_due(db, user_id)
    db.commit()
    ctx = ToolContext(db=db, user_id=user_id, food_providers=food_providers, calendar=calendar)
    action = actions.approve(db, ctx, action_id)
    db.commit()
    return action


@actions_router.post("/{action_id}/reject", response_model=ActionOut)
def reject_action(action_id: uuid.UUID, user_id: uuid.UUID = User, db: Session = Db):
    actions.expire_due(db, user_id)
    db.commit()
    action = actions.reject(db, user_id, action_id)
    db.commit()
    return action
