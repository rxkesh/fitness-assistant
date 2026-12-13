"""The agent loop: model turn -> tool calls -> results -> ... -> final answer.

Deliberately small. The model only ever sees tool specs and tool results; every effect
goes through a Tool, and every write through `actions.propose`.
"""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.agent import actions, context
from fitness.agent.models import AgentMessage, AgentRun, AgentSession, ProposedAction
from fitness.agent.schemas import ActionOut, RunOut, ToolStep
from fitness.agent.tools import Tool, ToolContext
from fitness.agent.workflows import RULES, get_workflow
from fitness.config import get_settings
from fitness.errors import ConflictError, DomainError, ProviderUnavailableError
from fitness.integrations.inference.provider import InferenceProvider, ToolCall

HISTORY_MESSAGES = 60
MAX_RESULT_CHARS = 20_000
STALE_RUN = timedelta(minutes=15)


def start_run(db: Session, session: AgentSession, text: str) -> AgentRun:
    """Create the run and store the user's message. One run per session at a time."""
    running = db.scalars(
        select(AgentRun).where(AgentRun.session_id == session.id, AgentRun.status == "running")
    ).all()
    for run in running:
        if datetime.now(UTC) - run.started_at < STALE_RUN:
            raise ConflictError("this session already has a run in progress")
        _finish(run, "failed", "abandoned")
    run = AgentRun(session_id=session.id, user_id=session.user_id, status="running")
    db.add(run)
    db.flush()
    db.add(_message(run, role="user", content=text))
    session.title = session.title or text[:80]
    session.updated_at = datetime.now(UTC)
    db.flush()
    return run


def execute_run(
    db: Session,
    run: AgentRun,
    provider: InferenceProvider,
    food_providers: dict,
    calendar=None,
) -> Iterator[dict]:
    """Drive the loop, committing after every step and yielding progress events.
    The last event is always `run_finished`."""
    session = db.get(AgentSession, run.session_id)
    workflow = get_workflow(session.workflow)
    tools = {t.name: t for t in workflow.toolset()}
    specs = [t.spec() for t in tools.values()]
    ctx = ToolContext(
        db=db,
        user_id=run.user_id,
        food_providers=food_providers,
        calendar=calendar,
        inference=provider,
        session_id=run.session_id,
    )
    system = {
        "role": "system",
        "content": f"{workflow.instructions}\n\n{RULES}\n\n# User context\n"
        + json.dumps(context.build(db, run.user_id), indent=1),
    }
    db.commit()
    yield {"type": "run_started", "run_id": str(run.id)}

    try:
        for _ in range(get_settings().agent_max_steps):
            turn = provider.complete(
                [system, *_history(db, run)], specs, workflow.model, f"fitness-{session.id.hex}"
            )
            run.model = turn.model or run.model
            run.input_tokens = (run.input_tokens or 0) + (turn.input_tokens or 0)
            run.output_tokens = (run.output_tokens or 0) + (turn.output_tokens or 0)
            for call in turn.tool_calls:
                call.id = uuid.uuid7().hex  # provider ids are not reliably unique
            db.add(
                _message(
                    run,
                    role="assistant",
                    content=turn.content,
                    tool_calls=[
                        {"id": c.id, "name": c.name, "arguments": c.arguments}
                        for c in turn.tool_calls
                    ]
                    or None,
                )
            )
            if turn.content:
                yield {"type": "message", "content": turn.content}
            if not turn.tool_calls:
                _finish(run, "completed")
                break
            for call in turn.tool_calls:
                yield {"type": "tool_call", "tool": call.name, "arguments": call.arguments}
                result = _invoke(db, ctx, tools, call, run)
                content = json.dumps(result, default=str)
                if len(content) > MAX_RESULT_CHARS:
                    size = len(content)
                    result = {
                        "ok": False,
                        "error": f"result too large ({size} characters); narrow the request",
                    }
                    content = json.dumps(result)
                db.add(_message(run, role="tool", content=content, tool_call_id=call.id))
                yield {"type": "tool_result", "tool": call.name, **result}
            db.commit()
        else:
            _finish(run, "failed", "step limit reached without a final answer")
    except ProviderUnavailableError as e:
        db.rollback()
        _finish(run, "failed", e.message)
    except Exception:
        db.rollback()
        _finish(run, "failed", "internal error")
        db.commit()
        raise
    db.commit()
    yield {"type": "run_finished", "run": run_out(db, run).model_dump(mode="json")}


def _invoke(db: Session, ctx: ToolContext, tools: dict[str, Tool], call: ToolCall, run: AgentRun):
    """Run one tool call. Every failure is returned to the model as data, never raised."""
    tool = tools.get(call.name)
    if tool is None:
        return {"ok": False, "error": f"unknown tool '{call.name}'"}
    if call.arguments is None:
        return {"ok": False, "error": "arguments were not a JSON object"}
    try:
        args = tool.args.model_validate(call.arguments)
    except ValidationError as e:
        errors = e.errors(include_url=False, include_context=False, include_input=False)
        return {"ok": False, "error": {"invalid_arguments": errors}}
    try:
        if tool.policy == "read":
            with db.begin_nested():  # a failed read must not poison the run's transaction
                return {"ok": True, "result": tool.handler(ctx, args)}
        action = actions.propose(db, ctx, tool, args, session_id=run.session_id, run_id=run.id)
    except DomainError as e:
        return {"ok": False, "error": e.message}
    if action.status == "completed":
        return {
            "ok": True,
            "status": "completed",
            "action_id": str(action.id),
            "result": action.result,
        }
    if action.status == "failed":
        return {"ok": False, "error": action.error, "action_id": str(action.id)}
    return {
        "ok": True,
        "status": "awaiting_user_approval",
        "action_id": str(action.id),
        "summary": action.summary,
        "note": "Nothing has been changed yet. The user must approve this action.",
    }


def _message(run: AgentRun, **fields) -> AgentMessage:
    return AgentMessage(
        id=uuid.uuid7(), session_id=run.session_id, run_id=run.id, user_id=run.user_id, **fields
    )


def _finish(run: AgentRun, status: str, error: str | None = None) -> None:
    run.status, run.error, run.finished_at = status, error, datetime.now(UTC)


def _history(db: Session, run: AgentRun) -> list[dict]:
    """Recent transcript in provider-neutral form. Failed runs are left out, so a run
    that died mid-tool-call can never leave the model a malformed conversation."""
    rows = db.scalars(
        select(AgentMessage)
        .join(AgentRun, AgentMessage.run_id == AgentRun.id)
        .where(
            AgentMessage.session_id == run.session_id,
            (AgentRun.status == "completed") | (AgentRun.id == run.id),
        )
        .order_by(AgentMessage.id.desc())
        .limit(HISTORY_MESSAGES)
    ).all()
    rows.reverse()
    while rows and rows[0].role != "user":  # never start mid-exchange
        rows.pop(0)
    out = []
    for m in rows:
        if m.role == "tool":
            out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
        elif m.tool_calls:
            out.append({"role": "assistant", "content": m.content, "tool_calls": m.tool_calls})
        else:
            out.append({"role": m.role, "content": m.content or ""})
    return out


def run_out(db: Session, run: AgentRun) -> RunOut:
    messages = db.scalars(
        select(AgentMessage).where(AgentMessage.run_id == run.id).order_by(AgentMessage.id)
    ).all()
    results = {m.tool_call_id: json.loads(m.content) for m in messages if m.role == "tool"}
    steps = []
    for m in messages:
        for call in m.tool_calls or []:
            r = results.get(call["id"], {"ok": False, "error": "no result recorded"})
            steps.append(
                ToolStep(
                    tool=call["name"],
                    arguments=call["arguments"],
                    ok=r["ok"],
                    result={k: v for k, v in r.items() if k not in ("ok", "error")} or None,
                    error=r.get("error"),
                )
            )
    last = messages[-1] if messages else None
    acts = db.scalars(
        select(ProposedAction).where(ProposedAction.run_id == run.id).order_by(ProposedAction.id)
    ).all()
    return RunOut(
        id=run.id,
        session_id=run.session_id,
        status=run.status,
        error=run.error,
        model=run.model,
        message=next((m.content for m in messages if m.role == "user"), ""),
        reply=last.content if last and last.role == "assistant" and not last.tool_calls else None,
        steps=steps,
        actions=[ActionOut.model_validate(a) for a in acts],
        input_tokens=run.input_tokens,
        output_tokens=run.output_tokens,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )
