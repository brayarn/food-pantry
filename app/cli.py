"""Setup commands run from a shell on the app host or in its container.

    uv run init-db          # create the tables
    uv run create-admin     # one-time: create the administrator account
    uv run import-pantries  # pull the current pantry directory

In the deployed stack: docker compose exec app uv run create-admin
"""

import argparse
import getpass
import json
import sys
from collections.abc import Callable

from sqlalchemy.engine import Engine

from app import accounts, directory
from app.config import get_settings
from app.db import init_db, make_engine, utcnow
from app.security import ValidationError

MAX_ATTEMPTS = 3


def create_admin(
    engine: Engine,
    ask: Callable[[str], str] = input,
    ask_secret: Callable[[str], str] = getpass.getpass,
    out: Callable[[str], None] = print,
) -> int:
    """Prompt for an admin username and password and save the account.

    Returns a process exit code: 0 if an admin was created, 1 otherwise.
    """
    with engine.begin() as conn:
        if accounts.admin_exists(conn):
            out("An admin account already exists. No changes made.")
            return 1

    for _ in range(MAX_ATTEMPTS):
        username = ask("Admin username: ")
        password = ask_secret("Admin password: ")
        if ask_secret("Repeat password: ") != password:
            out("Passwords did not match. Try again.")
            continue
        try:
            with engine.begin() as conn:
                user = accounts.create_user(conn, username, password, "admin")
        except ValidationError as exc:
            out(f"{exc} Try again.")
            continue
        except accounts.UsernameTaken:
            out("That username is taken. Try again.")
            continue
        out(f"Created admin account '{user.username}'.")
        return 0

    out("Too many failed attempts. No account created.")
    return 1


def init_db_main() -> None:
    engine = make_engine(get_settings().database_url)
    init_db(engine)
    print("Database tables are ready.")


def create_admin_main() -> None:
    engine = make_engine(get_settings().database_url)
    init_db(engine)  # harmless if init-db already ran
    sys.exit(create_admin(engine))


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile of a non-empty list."""
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * pct // 100))  # ceiling
    return ordered[int(rank) - 1]


def latency_report(engine: Engine) -> str:
    """Summarize every model reply (drafts and older sheets), for the README."""
    from sqlalchemy import select

    from app.db import referral_sheets, sheet_drafts

    cols = lambda t: (t.c.latency_ms, t.c.completion_tokens, t.c.check_problems_json, t.c.model_name)  # noqa: E731
    with engine.connect() as conn:
        # Every model reply is a draft (problems as first written, before review),
        # plus sheets saved before drafts existed, which have no draft.
        rows = conn.execute(select(*cols(sheet_drafts))).all()
        drafted = select(sheet_drafts.c.saved_sheet_id).where(sheet_drafts.c.saved_sheet_id.is_not(None))
        rows += conn.execute(
            select(*cols(referral_sheets)).where(referral_sheets.c.id.not_in(drafted))
        ).all()
    if not rows:
        return "No model replies yet. Write a few referral sheets, then run this again."

    latencies = [r.latency_ms for r in rows]
    rates = [
        r.completion_tokens / (r.latency_ms / 1000)
        for r in rows
        if r.completion_tokens and r.latency_ms
    ]
    flagged = sum(1 for r in rows if json.loads(r.check_problems_json))
    models = ", ".join(sorted({r.model_name for r in rows}))
    lines = [
        f"Model replies measured: {len(rows)} (model: {models})",
        f"Model latency per sheet: median {_percentile(latencies, 50) / 1000:.1f} s, "
        f"p90 {_percentile(latencies, 90) / 1000:.1f} s, "
        f"min {min(latencies) / 1000:.1f} s, max {max(latencies) / 1000:.1f} s",
    ]
    if rates:
        lines.append(f"Generation speed: median {_percentile(rates, 50):.1f} tokens/s")
    lines.append(
        f"Replies flagged by the output check before review: {flagged} of {len(rows)} "
        f"({100 * flagged / len(rows):.0f}%)"
    )
    return "\n".join(lines)


def latency_report_main() -> None:
    engine = make_engine(get_settings().database_url)
    init_db(engine)
    print(latency_report(engine))


def import_pantries_main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="import-pantries",
        description="Replace the pantry directory with the food bank's current data.",
    )
    parser.add_argument(
        "--file",
        help="Load a saved ArcGIS query response (JSON) instead of downloading.",
    )
    parser.add_argument(
        "--source",
        default=directory.DEFAULT_SOURCE,
        help="ArcGIS feature layer query URL to download from.",
    )
    args = parser.parse_args(argv)

    if args.file:
        with open(args.file) as f:
            data = json.load(f)
        pages = data if isinstance(data, list) else [data]
        source = f"file:{args.file}"
    else:
        print(f"Downloading from {args.source} ...")
        pages = list(directory.fetch_pages(args.source))
        source = args.source
    records = directory.features_from_pages(pages)

    engine = make_engine(get_settings().database_url)
    init_db(engine)
    with engine.begin() as conn:
        pantry_count, slot_count = directory.load_directory(conn, records, source, utcnow())
    print(
        f"Loaded {pantry_count} pantries with {slot_count} distribution slots "
        f"from {len(records)} records."
    )
