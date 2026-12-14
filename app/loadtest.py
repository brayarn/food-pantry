"""Load test: how the private vLLM server behaves as simultaneous requests grow.

Answers the project's "what if twenty times as many requests arrived at once?"
question with measurements instead of a guess. For each concurrency level it
sends that many copies of a real referral prompt to vLLM at the same moment
and records each reply's latency and token count.

    docker compose exec app load-test                    # levels 1, 5, 10, 20
    docker compose exec app load-test --levels 1,2,4,8 --rounds 2

It calls vLLM directly (the same client and prompt the app uses), so it
measures the model server, not nginx or the database. With --limit, requests
go through the app's request limit first (app/limiter.py), and those it turns
away are counted. Run it when nobody is using the app: it keeps the model busy
for a few minutes.

    docker compose exec app load-test --levels 30 --limit 20 --wait 60
"""

import argparse
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from app.limiter import LimitedWriter, ModelBusy
from app.llm import Generation, ModelUnavailable, build_messages
from app.search import SearchResult, search, validate_query

# Used only when the directory has no match for the chosen search.
FALLBACK_PROMPT = [
    {"role": "system", "content": "You help food pantry volunteers. Write short, plain notes."},
    {
        "role": "user",
        "content": (
            "The client can pick up food on Saturday 9:00 AM to 12:00 PM, near 20747.\n\n"
            "Pantries open then, closest first:\n"
            "1. Example Pantry, 100 Example Ave, District Heights, MD 20747. "
            "Phone (555) 010-0101. Open Saturday 9:00 AM to 11:00 AM (Every Week).\n\n"
            "Write 3 to 5 short sentences to the client: which pantry to try first and "
            "when, whether they need an appointment, and what to bring."
        ),
    },
]


@dataclass
class LevelResult:
    concurrency: int
    rounds: int
    wall_seconds: float = 0.0
    latencies_ms: list[int] = field(default_factory=list)
    tokens: int = 0
    failures: int = 0
    busy: int = 0  # turned away by the app's request limit (--limit)

    @property
    def attempted(self) -> int:
        return self.concurrency * self.rounds

    @property
    def succeeded(self) -> int:
        return len(self.latencies_ms)

    def latency_s(self, pct: float) -> float | None:
        if not self.latencies_ms:
            return None
        ordered = sorted(self.latencies_ms)
        rank = max(1, -(-len(ordered) * pct // 100))  # nearest rank, ceiling
        return ordered[int(rank) - 1] / 1000

    @property
    def median_s(self) -> float | None:
        if not self.latencies_ms:
            return None
        return statistics.median(self.latencies_ms) / 1000

    @property
    def tokens_per_s(self) -> float:
        """Tokens the server produced per second, across all requests together."""
        return self.tokens / self.wall_seconds if self.wall_seconds else 0.0

    @property
    def requests_per_min(self) -> float:
        return 60 * self.succeeded / self.wall_seconds if self.wall_seconds else 0.0


def run_level(writer, messages: list[dict], concurrency: int, rounds: int = 1) -> LevelResult:
    """Send `concurrency` requests at once, `rounds` times, and collect the results."""
    result = LevelResult(concurrency=concurrency, rounds=rounds)

    def one(_):
        try:
            return writer.write(messages)
        except ModelBusy:
            return "busy"
        except ModelUnavailable:
            return None

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for _ in range(rounds):
            started = time.perf_counter()
            replies: list[Generation | str | None] = list(pool.map(one, range(concurrency)))
            result.wall_seconds += time.perf_counter() - started
            for reply in replies:
                if reply == "busy":
                    result.busy += 1
                elif reply is None:
                    result.failures += 1
                else:
                    result.latencies_ms.append(reply.latency_ms)
                    result.tokens += reply.completion_tokens or 0
    return result


def _fmt(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def markdown_table(results: list[LevelResult]) -> str:
    lines = [
        "| Simultaneous requests | Succeeded | Turned away (busy) | Median latency (s) "
        "| p90 latency (s) | Slowest (s) | Server tokens/s | Sheets per minute |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in results:
        lines.append(
            f"| {r.concurrency} | {r.succeeded}/{r.attempted} | {r.busy} | {_fmt(r.median_s)} "
            f"| {_fmt(r.latency_s(90))} | {_fmt(r.latency_s(100))} "
            f"| {r.tokens_per_s:.1f} | {r.requests_per_min:.1f} |"
        )
    return "\n".join(lines)


def csv_rows(results: list[LevelResult]) -> str:
    rows = ["concurrency,attempted,succeeded,failures,busy,median_s,p90_s,max_s,tokens_per_s,requests_per_min,wall_s"]
    for r in results:
        rows.append(
            f"{r.concurrency},{r.attempted},{r.succeeded},{r.failures},{r.busy},"
            f"{_fmt(r.median_s, 3)},{_fmt(r.latency_s(90), 3)},{_fmt(r.latency_s(100), 3)},"
            f"{r.tokens_per_s:.2f},{r.requests_per_min:.2f},{r.wall_seconds:.2f}"
        )
    return "\n".join(rows)


def _prompt(engine, settings, area, day, start, end) -> tuple[list[dict], str]:
    area, weekday, start_min, end_min = validate_query(area, day, start, end)
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    with engine.connect() as conn:
        result: SearchResult = search(
            conn, area, weekday, start_min, end_min, settings.search_radius_miles, today
        )
    if not result.matches:
        return FALLBACK_PROMPT, "a fixed example prompt (no directory match for that search)"
    return build_messages(result), f"the real prompt for {area}, {result.window} ({len(result.matches)} pantries)"


def main(argv: list[str] | None = None) -> None:
    from app.config import get_settings
    from app.db import init_db, make_engine
    from app.llm import VLLMWriter

    parser = argparse.ArgumentParser(prog="load-test", description=__doc__.split("\n\n")[0])
    parser.add_argument("--levels", default="1,5,10,20",
                        help="comma-separated numbers of simultaneous requests (default 1,5,10,20)")
    parser.add_argument("--rounds", type=int, default=1,
                        help="how many times to repeat each level (default 1)")
    parser.add_argument("--area", default="20747")
    parser.add_argument("--day", default="5", help="0 = Monday ... 6 = Sunday (default 5, Saturday)")
    parser.add_argument("--start", default="09:00")
    parser.add_argument("--end", default="12:00")
    parser.add_argument("--csv", help="also write the results to this CSV file")
    parser.add_argument("--limit", type=int,
                        help="send requests through the app's request limit with this many slots")
    parser.add_argument("--wait", type=float, default=60.0,
                        help="with --limit: seconds a request waits for a slot (default 60)")
    args = parser.parse_args(argv)
    levels = [int(x) for x in args.levels.split(",") if x.strip()]

    settings = get_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    messages, described = _prompt(engine, settings, args.area, args.day, args.start, args.end)
    writer = VLLMWriter(
        base_url=settings.vllm_base_url,
        api_key=settings.vllm_api_key,
        model=settings.vllm_model,
        timeout=settings.vllm_timeout_seconds,
        max_tokens=settings.vllm_max_tokens,
    )

    if args.limit:
        writer = LimitedWriter(writer, args.limit, args.wait)
    print(f"Model: {settings.vllm_model} at {settings.vllm_base_url}")
    if args.limit:
        print(f"Through the app's request limit: {args.limit} at once, waiting up to {args.wait:.0f} s")
    print(f"Prompt: {described}; max_tokens={settings.vllm_max_tokens}")
    print("Warming up with one request ...", flush=True)
    warm = run_level(writer, messages, 1)
    if warm.failures:
        raise SystemExit("The warm-up request failed. Check VLLM_BASE_URL, VLLM_API_KEY, and that vLLM is running.")

    results = []
    for level in levels:
        print(f"Sending {level} simultaneous request(s) x {args.rounds} round(s) ...", flush=True)
        r = run_level(writer, messages, level, args.rounds)
        print(
            f"  done in {r.wall_seconds:.1f} s: median {_fmt(r.median_s)} s, "
            f"{r.tokens_per_s:.1f} tokens/s, {r.busy} turned away, {r.failures} failed",
            flush=True,
        )
        results.append(r)

    print("\nResults (paste into the README):\n")
    print(markdown_table(results))
    if args.csv:
        with open(args.csv, "w") as f:
            f.write(csv_rows(results) + "\n")
        print(f"\nCSV written to {args.csv}")
