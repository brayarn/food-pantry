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
