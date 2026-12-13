import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fitness.infrastructure.database.base import Base, IdMixin, TimestampMixin


class AgentSession(IdMixin, TimestampMixin, Base):
    """A conversation with one workflow."""

    __tablename__ = "agent_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    workflow: Mapped[str]
    title: Mapped[str | None]


class AgentRun(IdMixin, Base):
    """One user message and everything the agent did to answer it."""

    __tablename__ = "agent_runs"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(server_default="running")  # running|completed|failed
    model: Mapped[str | None]
    error: Mapped[str | None]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]


class AgentMessage(IdMixin, Base):
    """The transcript. Tool calls and their results are messages too, so this table is
    also the record of every tool invocation and what it returned."""

    __tablename__ = "agent_messages"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    role: Mapped[str]  # user | assistant | tool
    content: Mapped[str | None] = mapped_column(Text)
    tool_calls: Mapped[list[dict] | None] = mapped_column(JSONB)  # assistant: [{id,name,arguments}]
    tool_call_id: Mapped[str | None]  # tool
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProposedAction(IdMixin, TimestampMixin, Base):
    """A change the agent wants to make. The agent never writes domain data directly:
    every write is one of these rows, executed only by policy or by the user's approval.
    Kept after its session is deleted, as the audit trail of what the agent did."""

    __tablename__ = "proposed_actions"
    __table_args__ = (Index("ix_proposed_actions_user_status", "user_id", "status"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="SET NULL")
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL")
    )
    tool_name: Mapped[str]
    arguments: Mapped[dict] = mapped_column(JSONB)
    summary: Mapped[str]
    preview: Mapped[dict | list | None] = mapped_column(JSONB)  # dry-run result at proposal
    policy: Mapped[str]  # auto | approval: how this action was allowed to run
    # proposed -> executing -> completed | failed;  proposed -> rejected | expired
    status: Mapped[str] = mapped_column(server_default="proposed")
    result: Mapped[dict | list | None] = mapped_column(JSONB)
    error: Mapped[str | None]
    expires_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]
