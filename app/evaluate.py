"""Compare models on the app's real task: writing referral sheets.

`evaluate-model` picks a fixed set of searches from the pantry directory (the
ZIP codes and weekdays with the most distribution slots), sends each one's
real prompt to the model vLLM is serving, one at a time, and saves what came
back: latency, tokens, whether max_tokens cut the reply off, and what the
output check flagged. Run it once per model, then `compare-models` puts the
runs side by side.

    docker compose exec app evaluate-model --out /tmp/smollm.json
    # restart vLLM with another model on the model instance, then:
    docker compose exec app evaluate-model --model Qwen/Qwen2.5-0.5B-Instruct --out /tmp/qwen.json
    docker compose exec app compare-models /tmp/smollm.json /tmp/qwen.json

The cases depend only on the directory, so both runs use the same searches as
long as the directory is not re-imported in between.
"""

import argparse
import json
import statistics
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from app.db import pantries, pantry_hours
from app.llm import ModelUnavailable, build_messages, check_output
from app.search import WEEKDAYS, search

# A wide window so each case has several pantries to write about.
WINDOW = (8 * 60, 20 * 60)


def pick_cases(conn: Connection, n: int) -> list[dict]:
    """The n (ZIP, weekday) pairs with the most distribution slots."""
    slot_count = func.count(pantry_hours.c.id)
    rows = conn.execute(
        select(pantries.c.zip, pantry_hours.c.weekday, slot_count)
        .join(pantry_hours, pantry_hours.c.pantry_id == pantries.c.id)
        .where(pantries.c.zip.is_not(None))
        .group_by(pantries.c.zip, pantry_hours.c.weekday)
        .order_by(slot_count.desc(), pantries.c.zip, pantry_hours.c.weekday)
        .limit(n)
    ).all()
    return [{"area": r[0], "weekday": r[1]} for r in rows]


def evaluate(writer, conn: Connection, cases: list[dict], radius_miles: float, today: date,
             progress=print) -> list[dict]:
    records = []
    for i, case in enumerate(cases, start=1):
        result = search(conn, case["area"], case["weekday"], *WINDOW, radius_miles, today)
        record = {
            "area": case["area"],
            "day": WEEKDAYS[case["weekday"]],
            "pantries": len(result.matches),
        }
        if not result.matches:
            record["error"] = "no pantries matched"
        else:
            try:
                gen = writer.write(build_messages(result))
            except ModelUnavailable as exc:
                record["error"] = f"model unavailable: {exc}"
            else:
                problems = check_output(gen.text, result)
                record.update(
                    latency_ms=gen.latency_ms,
                    completion_tokens=gen.completion_tokens,
                    finish_reason=gen.finish_reason,
                    words=len(gen.text.split()),
                    problems=problems,
                    text=gen.text,
                )
        records.append(record)
        status = record.get("error") or (
            f"{record['latency_ms'] / 1000:.1f} s, {record['completion_tokens']} tokens, "
            f"{len(record['problems'])} flagged"
        )
        progress(f"  case {i}/{len(cases)}: {record['area']} {record['day']}: {status}")
    return records


def _share(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "n/a"


def summarize(records: list[dict]) -> dict:
    done = [r for r in records if "error" not in r]
    n = len(done)

    def count(prefix: str | tuple[str, ...]) -> int:
        return sum(1 for r in done if any(p.startswith(prefix) for p in r["problems"]))

    return {
        "cases": f"{n}/{len(records)}",
        "median_latency_s": f"{statistics.median(r['latency_ms'] for r in done) / 1000:.1f}" if done else "n/a",
        "median_tokens": f"{statistics.median(r['completion_tokens'] or 0 for r in done):.0f}" if done else "n/a",
        "median_words": f"{statistics.median(r['words'] for r in done):.0f}" if done else "n/a",
        "cut_off": _share(sum(1 for r in done if r.get("finish_reason") == "length"), n),
        "flagged": _share(sum(1 for r in done if r["problems"]), n),
        "wrong_phone": _share(count("Phone number"), n),
        "wrong_time": _share(count("Time "), n),
        "no_pantry_named": _share(count("The note does not name"), n),
        "echoes_prompt": _share(count("Repeats the prompt"), n),
        "copies_example": _share(count("Copies the worked example"), n),
        "placeholder": _share(count("Contains a placeholder"), n),
        "wrong_frequency": _share(count(("Says every", "Says weekly")), n),
        "wrong_appointment": _share(count("Mentions an appointment"), n),
    }


ROWS = [
    ("cases", "Cases completed"),
    ("median_latency_s", "Median time per sheet (s)"),
    ("median_tokens", "Median tokens per sheet"),
    ("median_words", "Median words per sheet"),
    ("cut_off", "Cut off by max_tokens"),
    ("flagged", "Flagged by the output check"),
    ("wrong_phone", "... phone number not in directory"),
    ("wrong_time", "... time not in listed hours"),
    ("no_pantry_named", "... names none of the pantries"),
    ("echoes_prompt", "... repeats the prompt instead of a note"),
    ("copies_example", "... copies the worked example"),
    ("placeholder", "... leaves a [placeholder]"),
    ("wrong_frequency", "... claims a weekly schedule that isn't"),
    ("wrong_appointment", "... claims an appointment that isn't required"),
]


def recheck(conn: Connection, runs: list[dict], radius_miles: float, today: date) -> None:
    """Re-apply today's output check to saved runs, so every run is judged alike.

    Re-runs each record's search to get the facts its prompt contained. That is
    exact only while the directory has not been re-imported since the run.
    """
    for run in runs:
        for rec in run["records"]:
            if "error" in rec:
                continue
            result = search(conn, rec["area"], WEEKDAYS.index(rec["day"]), *WINDOW,
                            radius_miles, today)
            rec["problems"] = check_output(rec["text"], result)


def comparison_table(runs: list[dict], labels: list[str] | None = None) -> str:
    names = labels or [run["model"].split("/")[-1] for run in runs]
    summaries = [summarize(run["records"]) for run in runs]
    lines = [
        "| | " + " | ".join(names) + " |",
        "| --- |" + " ---: |" * len(names),
    ]
    for key, label in ROWS:
        lines.append(f"| {label} | " + " | ".join(s[key] for s in summaries) + " |")
    return "\n".join(lines)


def evaluate_main(argv: list[str] | None = None) -> None:
    from app.config import get_settings
    from app.db import init_db, make_engine
    from app.llm import VLLMWriter

    parser = argparse.ArgumentParser(prog="evaluate-model", description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", help="model name vLLM is serving (default: VLLM_MODEL)")
    parser.add_argument("--cases", type=int, default=10, help="how many searches (default 10)")
    parser.add_argument("--out", required=True, help="JSON file to save the run to, e.g. /tmp/smollm.json")
    args = parser.parse_args(argv)

    settings = get_settings()
    model = args.model or settings.vllm_model
    engine = make_engine(settings.database_url)
    init_db(engine)
    writer = VLLMWriter(
        base_url=settings.vllm_base_url, api_key=settings.vllm_api_key, model=model,
        timeout=settings.vllm_timeout_seconds, max_tokens=settings.vllm_max_tokens,
    )
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    with engine.connect() as conn:
        cases = pick_cases(conn, args.cases)
        if not cases:
            raise SystemExit("The pantry directory is empty. Run import-pantries first.")
        print(f"Evaluating {model} on {len(cases)} searches, max_tokens={settings.vllm_max_tokens} ...")
        records = evaluate(writer, conn, cases, settings.search_radius_miles, today)

    run = {
        "model": model,
        "max_tokens": settings.vllm_max_tokens,
        "run_at": datetime.now(ZoneInfo(settings.timezone)).isoformat(timespec="minutes"),
        "records": records,
    }
    with open(args.out, "w") as f:
        json.dump(run, f, indent=1)
    print("\n" + comparison_table([run]))
    print(f"\nSaved to {args.out}")


def compare_main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="compare-models",
                                     description="Compare saved evaluate-model runs.")
    parser.add_argument("runs", nargs="+", help="JSON files written by evaluate-model")
    parser.add_argument("--labels", help="comma-separated column names, one per run")
    parser.add_argument("--examples", type=int, default=1,
                        help="how many cases to print each model's sheet for (default 1)")
    parser.add_argument("--recheck", action="store_true",
                        help="re-apply the current output check to every run (needs the database)")
    args = parser.parse_args(argv)
    runs = [json.load(open(path)) for path in args.runs]
    labels = [x.strip() for x in args.labels.split(",")] if args.labels else None
    if labels and len(labels) != len(runs):
        raise SystemExit(f"--labels has {len(labels)} names for {len(runs)} runs.")

    if args.recheck:
        from app.config import get_settings
        from app.db import make_engine

        settings = get_settings()
        today = datetime.now(ZoneInfo(settings.timezone)).date()
        with make_engine(settings.database_url).connect() as conn:
            recheck(conn, runs, settings.search_radius_miles, today)
        print("All runs checked with the current output check.\n")

    print(comparison_table(runs, labels))
    names = labels or [r["model"] for r in runs]
    print("\nmax_tokens: " + ", ".join(f"{n}={r['max_tokens']}" for n, r in zip(names, runs)))
    # Pair examples by search, not position: a directory refresh can reorder cases.
    for first in runs[0]["records"][: args.examples]:
        key = (first["area"], first["day"])
        print(f"\n--- Example: {first['area']}, {first['day']} ---")
        for name, run in zip(names, runs):
            rec = next((r for r in run["records"] if (r["area"], r["day"]) == key), None)
            print(f"\n[{name}]")
            if rec is None:
                print("(this run did not include this search)")
                continue
            print(rec.get("text") or rec.get("error"))
            if rec.get("problems"):
                print("Flagged: " + "; ".join(rec["problems"]))
