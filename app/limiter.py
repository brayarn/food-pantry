"""Cap how many requests the app sends to vLLM at once.

The load test found that 20 simultaneous requests all succeed (slowest
reply 78 s with Qwen2.5-0.5B on the m7i-flex.large), but that each extra
request slows every reply, and somewhere past about 40 the slowest would
exceed the app's 120 s timeout. Rather than let that happen, the app lets at
most VLLM_MAX_CONCURRENT requests use the model at once. Others wait up to
VLLM_QUEUE_WAIT_SECONDS for a slot; if none frees up, they fail at once with
ModelBusy and the volunteer is told to try again, instead of waiting two
minutes for a timeout.

The limit is per app process. The app runs one uvicorn process, so it is the
limit for the whole site; with more processes or instances, it would need a
shared counter (for example in PostgreSQL or Redis).
"""

import logging
import threading
import time

from app.llm import Generation, ModelUnavailable

log = logging.getLogger("app.limiter")


class ModelBusy(ModelUnavailable):
    """Every model slot stayed busy for the whole wait."""

    def __init__(self, limit: int, waited_s: float):
        super().__init__(f"all {limit} model slots busy after waiting {waited_s:.0f} s")
        self.limit = limit
        self.waited_s = waited_s


class LimitedWriter:
    """Wraps a writer so at most `max_concurrent` calls run at the same time."""

    def __init__(self, writer, max_concurrent: int, wait_seconds: float):
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        self.writer = writer
        self.max_concurrent = max_concurrent
        self.wait_seconds = wait_seconds
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._lock = threading.Lock()
        self.in_flight = 0
        self.waiting = 0

    def write(self, messages: list[dict]) -> Generation:
        with self._lock:
            self.waiting += 1
        started = time.perf_counter()
        got_slot = self._slots.acquire(timeout=self.wait_seconds)
        waited = time.perf_counter() - started
        with self._lock:
            self.waiting -= 1
            if got_slot:
                self.in_flight += 1
            in_flight, waiting = self.in_flight, self.waiting
        if not got_slot:
            log.warning("model busy: turned a request away after %.1f s (%d in flight, %d waiting)",
                        waited, in_flight, waiting)
            raise ModelBusy(self.max_concurrent, waited)
        if waited >= 1:
            log.info("waited %.1f s for a model slot (%d in flight)", waited, in_flight)
        try:
            return self.writer.write(messages)
        finally:
            with self._lock:
                self.in_flight -= 1
            self._slots.release()
