"""Proposed actions: the only path by which the agent changes user data.

    proposed ──approve──▶ executing ──▶ completed | failed
        ├──reject──▶ rejected
        └──(time)──▶ expired

Tools with policy "auto" go straight to executing, but still leave a row here.
"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from fitness.agent.models import ProposedAction
from fitness.agent.tools import REGISTRY, Tool, ToolContext
from fitness.config import get_settings
from fitness.errors import ConflictError, DomainError, NotFoundError
from fitness.profiles.service import get_profile


def effective_policy(db: Session, user_id: uuid.UUID, tool: Tool) -> str:
    if tool.policy != "approval":
        return tool.policy
    if tool.configurable:
        override = get_profile(db, user_id).agent_tool_policies.get(tool.name)
        if override in ("auto", "approval"):
            return override
    return "approval"


def set_policy(db: Session, user_id: uuid.UUID, tool_name: str, policy: str) -> None:
    tool = REGISTRY.get(tool_name)
    if tool is None:
        raise NotFoundError("tool not found")
    if not tool.configurable:
        raise DomainError(f"the approval policy of '{tool_name}' cannot be changed")
    profile = get_profile(db, user_id)
    profile.agent_tool_policies = {**profile.agent_tool_policies, tool_name: policy}
    db.flush()


def propose(
    db: Session,
    ctx: ToolContext,
    tool: Tool,
    args: BaseModel,
    *,
    session_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
) -> ProposedAction:
    """Record a write the agent wants to make, and run it only if policy allows.

    Raises DomainError when the action could not succeed (unknown ids, invalid values),
    so the model hears about it now rather than the user at approval time.
    """
    policy = effective_policy(db, ctx.user_id, tool)
    arguments = args.model_dump(mode="json", exclude_unset=True)
    preview = None

    if policy == "approval":
        duplicate = db.scalar(
            select(ProposedAction).where(
                ProposedAction.user_id == ctx.user_id,
                ProposedAction.session_id == session_id,
                ProposedAction.tool_name == tool.name,
                ProposedAction.status == "proposed",
                ProposedAction.arguments == arguments,
            )
        )
        if duplicate is not None:
            return duplicate
        # Dry run inside a savepoint that is always rolled back: validates the action
        # against real data and yields a preview, without changing anything.
        savepoint = db.begin_nested()
        try:
            preview = tool.handler(replace(ctx, idempotency_key=None), args)
        finally:
            savepoint.rollback()

    action = ProposedAction(
        user_id=ctx.user_id,
        session_id=session_id,
        run_id=run_id,
        tool_name=tool.name,
        arguments=arguments,
        summary=tool.summary(args),
        preview=preview,
        policy=policy,
        status="proposed",
        expires_at=datetime.now(UTC) + timedelta(days=get_settings().agent_action_ttl_days),
    )
    db.add(action)
    db.flush()
    if policy == "auto":
        execute(db, ctx, action)
    return action


def execute(db: Session, ctx: ToolContext, action: ProposedAction) -> None:
    action.status = "executing"
    action.decided_at = datetime.now(UTC)
    try:
        tool = REGISTRY.get(action.tool_name)
        if tool is None:
            raise DomainError(f"tool '{action.tool_name}' no longer exists")
        args = tool.args.model_validate(action.arguments)
        with db.begin_nested():
            # Keyed on the action, so executing it twice can never write twice.
            keyed = replace(ctx, idempotency_key=f"action:{action.id}")
            action.result = tool.handler(keyed, args)
        action.status = "completed"
    except DomainError as e:
        action.status, action.error = "failed", e.message
    except ValidationError as e:
        action.status, action.error = (
            "failed",
            f"arguments are no longer valid: {e.error_count()} error(s)",
        )
    db.flush()


def expire_due(db: Session, user_id: uuid.UUID) -> None:
    db.execute(
        update(ProposedAction)
        .where(
            ProposedAction.user_id == user_id,
            ProposedAction.status == "proposed",
            ProposedAction.expires_at < datetime.now(UTC),
        )
        .values(status="expired")
    )


def get(db: Session, user_id: uuid.UUID, action_id: uuid.UUID, *, lock: bool = False):
    stmt = select(ProposedAction).where(
        ProposedAction.id == action_id, ProposedAction.user_id == user_id
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    action = db.scalar(stmt)
    if action is None:
        raise NotFoundError("action not found")
    return action


def list_actions(
    db: Session, user_id: uuid.UUID, *, status: str | None = None, limit: int = 100
) -> list[ProposedAction]:
    stmt = select(ProposedAction).where(ProposedAction.user_id == user_id)
    if status:
        stmt = stmt.where(ProposedAction.status == status)
    return list(db.scalars(stmt.order_by(ProposedAction.id.desc()).limit(limit)))


def _pending(db: Session, user_id: uuid.UUID, action_id: uuid.UUID) -> ProposedAction:
    # Row lock: two concurrent approvals cannot both pass this check.
    action = get(db, user_id, action_id, lock=True)
    if action.status != "proposed":
        raise ConflictError(f"action is already {action.status}")
    return action


def approve(db: Session, ctx: ToolContext, action_id: uuid.UUID) -> ProposedAction:
    action = _pending(db, ctx.user_id, action_id)
    execute(db, replace(ctx, user_approved=True), action)
    return action


def reject(db: Session, user_id: uuid.UUID, action_id: uuid.UUID) -> ProposedAction:
    action = _pending(db, user_id, action_id)
    action.status = "rejected"
    action.decided_at = datetime.now(UTC)
    db.flush()
    return action


def withdraw(
    db: Session, user_id: uuid.UUID, action_id: uuid.UUID, session_id: uuid.UUID | None
) -> ProposedAction:
    """The agent takes back its own pending proposal (a mistake it noticed), so the user
    is not left choosing between two. Only within the conversation that proposed it."""
    action = _pending(db, user_id, action_id)
    if session_id is None or action.session_id != session_id:
        raise DomainError("that proposal was not made in this conversation")
    action.status = "withdrawn"
    action.decided_at = datetime.now(UTC)
    db.flush()
    return action
