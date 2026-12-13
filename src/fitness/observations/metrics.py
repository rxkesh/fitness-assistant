"""Registry of observable metrics and their canonical storage units."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    kind: str
    unit: str
    min: float
    max: float


_METRICS = [
    Metric("body_weight", "kg", 20, 400),
    Metric("body_fat", "percent", 2, 70),
    Metric("waist", "cm", 30, 250),
    Metric("resting_heart_rate", "bpm", 20, 200),
    Metric("heart_rate_variability", "ms", 1, 400),
    Metric("sleep_duration", "min", 0, 1440),
    Metric("steps", "count", 0, 200_000),
]
METRICS: dict[str, Metric] = {m.kind: m for m in _METRICS}
