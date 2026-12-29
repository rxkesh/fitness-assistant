"""Keeps fitness's own R2P token alive: asks for the next one near its end.

Only for a token kept in a file (FITNESS_INFERENCE_SERVICE_TOKEN_FILE); one in the
settings ends on its day. `ServiceKey` decides when to ask, so looking often is cheap.
"""

import logging
import threading

from fitness.integrations.inference.registry import service_key

log = logging.getLogger(__name__)


class KeyKeeper:
    def __init__(self, interval_seconds: float = 900):
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="r2p-key", daemon=True)

    def start(self) -> None:
        if service_key() is not None:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while True:
            try:
                key = service_key()
                if key is not None:
                    key.renew()
            except Exception as error:  # the next look tries again
                log.warning("the R2P token could not be looked at: %s", type(error).__name__)
            if self._stop.wait(self._interval):
                return
