import uuid
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ObservationCreate(BaseModel):
    kind: str
    value: float = Field(description="In the metric's canonical unit (see GET /metrics).")
    observed_at: AwareDatetime | None = None  # defaults to now
    source: Literal["manual", "wearable", "import"] = "manual"
    external_id: str | None = Field(default=None, max_length=200)


class ObservationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    value: float
    unit: str
    observed_at: datetime
    source: str
    external_id: str | None
    created_at: datetime


class MetricOut(BaseModel):
    kind: str
    unit: str
    min: float
    max: float
