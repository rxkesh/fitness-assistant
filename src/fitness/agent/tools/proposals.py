import uuid

from pydantic import BaseModel

from fitness.agent.tools.base import ToolContext, tool


class ProposalRef(BaseModel):
    action_id: uuid.UUID


@tool(
    "withdraw_proposal",
    "Take back a proposal you made in this conversation that is still awaiting approval, "
    "because it was wrong (action_id from its result). Use this instead of asking the user "
    "to reject it, then propose the corrected one.",
    ProposalRef,
)
def withdraw_proposal(ctx: ToolContext, args: ProposalRef):
    from fitness.agent import actions  # late: actions imports the tool registry

    action = actions.withdraw(ctx.db, ctx.user_id, args.action_id, ctx.session_id)
    return {"action_id": str(action.id), "status": action.status, "summary": action.summary}
