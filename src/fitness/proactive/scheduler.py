"""Runs the checks inside the API process, every few minutes."""

import logging
import threading

from fitness.infrastructure.database.session import get_sessionmaker
from fitness.integrations.inference.registry import get_background_inference_provider
from fitness.proactive import service

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, interval_seconds: float):
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="proactive", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        # First run shortly after start, then on the interval.
        wait = min(10.0, self._interval)
        while not self._stop.wait(wait):
            wait = self._interval
            try:
                with get_sessionmaker()() as db:
                    service.run_all(db, get_background_inference_provider())
            except Exception:
                log.exception("proactive run failed")
