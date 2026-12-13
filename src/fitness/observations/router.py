import uuid

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime
from sqlalchemy.orm import Session

from fitness.identity.provider import get_current_user_id
from fitness.infrastructure.database.session import get_session
from fitness.observations import service
from fitness.observations.metrics import METRICS
from fitness.observations.models import Observation
from fitness.observations.schemas import MetricOut, ObservationCreate, ObservationOut

router = APIRouter(prefix="/v1/observations", tags=["observations"])


def to_out(obs: Observation) -> ObservationOut:
    out = ObservationOut.model_validate(
        {
            **{c.key: getattr(obs, c.key) for c in Observation.__table__.columns},
            "unit": METRICS[obs.kind].unit,
        }
    )
    return out


@router.get("/metrics", response_model=list[MetricOut])
def list_metrics():
    return [MetricOut(**vars(m)) for m in METRICS.values()]


@router.post("", response_model=ObservationOut, status_code=201)
def record_observation(
    data: ObservationCreate,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    obs = service.record(db, user_id, data)
    db.commit()
    return to_out(obs)


@router.get("", response_model=list[ObservationOut])
def list_observations(
    kind: str | None = None,
    start: AwareDatetime | None = None,
    end: AwareDatetime | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    rows = service.list_observations(db, user_id, kind=kind, start=start, end=end, limit=limit)
    return [to_out(o) for o in rows]


@router.delete("/{observation_id}", status_code=204)
def delete_observation(
    observation_id: uuid.UUID,
    user_id: uuid.UUID = Depends(get_current_user_id),
    db: Session = Depends(get_session),
):
    service.delete(db, user_id, observation_id)
    db.commit()
