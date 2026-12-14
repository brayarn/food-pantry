import threading
import time

from app.llm import Generation, ModelUnavailable
from app.limiter import LimitedWriter
from app.loadtest import LevelResult, csv_rows, markdown_table, run_level

MESSAGES = [{"role": "user", "content": "hi"}]


class SlowWriter:
    """Pretends to be vLLM: each call sleeps briefly and reports fixed numbers."""

    def __init__(self, fail_every: int = 0):
        self.fail_every = fail_every
        self.calls = 0
        self.max_in_flight = 0
        self._in_flight = 0
        self._lock = threading.Lock()

    def write(self, messages):
        with self._lock:
            self.calls += 1
            n = self.calls
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            time.sleep(0.05)
            if self.fail_every and n % self.fail_every == 0:
                raise ModelUnavailable("timeout")
            return Generation(text="ok", model="fake", latency_ms=1000 * n, completion_tokens=10)
        finally:
            with self._lock:
                self._in_flight -= 1


def test_requests_in_a_level_run_at_the_same_time():
    writer = SlowWriter()
    result = run_level(writer, MESSAGES, concurrency=5)
    assert writer.calls == 5
    assert writer.max_in_flight == 5
    # Five 50 ms calls in parallel finish well under 5 x 50 ms.
    assert result.wall_seconds < 0.2


def test_results_are_aggregated():
    result = run_level(SlowWriter(), MESSAGES, concurrency=4, rounds=2)
    assert result.attempted == 8
    assert result.succeeded == 8
    assert result.tokens == 80
    assert result.tokens_per_s == 80 / result.wall_seconds
    assert result.latency_s(100) == 8.0


def test_failures_are_counted_not_raised():
    result = run_level(SlowWriter(fail_every=2), MESSAGES, concurrency=4)
    assert result.failures == 2
    assert result.succeeded == 2


def test_markdown_and_csv_output():
    r = LevelResult(concurrency=5, rounds=1, wall_seconds=10.0,
                    latencies_ms=[2000, 4000, 6000, 8000, 10000], tokens=500)
    empty = LevelResult(concurrency=20, rounds=1, wall_seconds=30.0, failures=20)
    table = markdown_table([r, empty])
    assert "| 5 | 5/5 | 0 | 6.0 | 10.0 | 10.0 | 50.0 | 30.0 |" in table
    assert "| 20 | 0/20 | 0 | n/a | n/a | n/a | 0.0 | 0.0 |" in table
    rows = csv_rows([r]).splitlines()
    assert rows[0].startswith("concurrency,")
    assert rows[1] == "5,5,5,0,0,6.000,10.000,10.000,50.00,30.00,10.00"


def test_requests_beyond_the_limit_are_counted_as_turned_away():
    # 6 at once through a 2-slot limit that waits only 10 ms: 4 are turned away.
    limited = LimitedWriter(SlowWriter(), max_concurrent=2, wait_seconds=0.01)
    result = run_level(limited, MESSAGES, concurrency=6)
    assert result.succeeded == 2
    assert result.busy == 4
    assert result.failures == 0
