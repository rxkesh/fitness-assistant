import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from fitness.errors import DomainError, NotFoundError
from fitness.observations.metrics import METRICS
from fitness.observations.models import Observation
from fitness.observations.schemas import ObservationCreate


def record(db: Session, user_id: uuid.UUID, data: ObservationCreate) -> Observation:
    metric = METRICS.get(data.kind)
    if metric is None:
        raise DomainError(f"unknown metric kind: {data.kind}")
    if not metric.min <= data.value <= metric.max:
        raise DomainError(
            f"{data.kind} must be between {metric.min} and {metric.max} {metric.unit}"
        )
    if data.external_id is not None:
        existing = db.scalar(
            select(Observation).where(
                Observation.user_id == user_id,
                Observation.source == data.source,
                Observation.external_id == data.external_id,
            )
        )
        if existing is not None:
            return existing
    obs = Observation(
        user_id=user_id,
        kind=data.kind,
        value=data.value,
        observed_at=data.observed_at or datetime.now(UTC),
        source=data.source,
        external_id=data.external_id,
    )
    db.add(obs)
    db.flush()
    return obs


def list_observations(
    db: Session,
    user_id: uuid.UUID,
    *,
    kind: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 200,
) -> list[Observation]:
    q = select(Observation).where(Observation.user_id == user_id)
    if kind:
        q = q.where(Observation.kind == kind)
    if start:
        q = q.where(Observation.observed_at >= start)
    if end:
        q = q.where(Observation.observed_at < end)
    return list(db.scalars(q.order_by(Observation.observed_at.desc()).limit(limit)))


def latest(db: Session, user_id: uuid.UUID, kind: str) -> Observation | None:
    rows = list_observations(db, user_id, kind=kind, limit=1)
    return rows[0] if rows else None


def delete(db: Session, user_id: uuid.UUID, observation_id: uuid.UUID) -> None:
    obs = db.scalar(
        select(Observation).where(Observation.id == observation_id, Observation.user_id == user_id)
    )
    if obs is None:
        raise NotFoundError("observation not found")
    db.delete(obs)
    db.flush()
