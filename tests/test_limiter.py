import threading
import time

import pytest

from app.limiter import LimitedWriter, ModelBusy
from app.llm import Generation

MESSAGES = [{"role": "user", "content": "hi"}]


class SlowWriter:
    """Pretends to be vLLM: each call takes `seconds` and counts overlap."""

    def __init__(self, seconds=0.2):
        self.seconds = seconds
        self.max_in_flight = 0
        self._in_flight = 0
        self._lock = threading.Lock()

    def write(self, messages):
        with self._lock:
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
        time.sleep(self.seconds)
        with self._lock:
            self._in_flight -= 1
        return Generation(text="ok", model="fake", latency_ms=200, completion_tokens=10)


def call_at_once(writer, n):
    """Call writer.write from n threads at the same moment; return their outcomes."""
    outcomes = [None] * n
    start = threading.Barrier(n)

    def run(i):
        start.wait()
        try:
            outcomes[i] = writer.write(MESSAGES)
        except ModelBusy as exc:
            outcomes[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return outcomes


def test_never_more_than_the_limit_reach_the_model():
    model = SlowWriter(0.1)
    limited = LimitedWriter(model, max_concurrent=2, wait_seconds=5)
    outcomes = call_at_once(limited, 6)
    assert all(isinstance(o, Generation) for o in outcomes)  # all waited their turn
    assert model.max_in_flight == 2
    assert limited.in_flight == 0 and limited.waiting == 0


def test_requests_that_wait_too_long_are_turned_away():
    limited = LimitedWriter(SlowWriter(0.5), max_concurrent=2, wait_seconds=0.05)
    outcomes = call_at_once(limited, 5)
    busy = [o for o in outcomes if isinstance(o, ModelBusy)]
    assert len(busy) == 3
    assert busy[0].limit == 2
    assert limited.in_flight == 0 and limited.waiting == 0


def test_a_failing_model_call_frees_its_slot():
    class Broken:
        def write(self, messages):
            raise RuntimeError("boom")

    limited = LimitedWriter(Broken(), max_concurrent=1, wait_seconds=0.05)
    for _ in range(3):  # would be ModelBusy on the 2nd call if the slot leaked
        with pytest.raises(RuntimeError):
            limited.write(MESSAGES)
    assert limited.in_flight == 0


def test_limit_must_be_positive():
    with pytest.raises(ValueError):
        LimitedWriter(SlowWriter(), max_concurrent=0, wait_seconds=1)
