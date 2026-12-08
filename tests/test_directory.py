import json
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import directory
from app.db import pantries, pantry_hours

SAMPLE = Path(__file__).parent / "data" / "sample_get_help.json"


def sample_records():
    return directory.features_from_pages([json.loads(SAMPLE.read_text())])


def load(conn):
    return directory.load_directory(conn, sample_records(), "test", datetime(2026, 12, 8, 12, 0))


@pytest.mark.parametrize(
    "text, minutes",
    [
        ("9:00 AM", 540),
        ("12:00 PM", 720),
        ("12:30 AM", 30),
        ("1:00 PM", 780),
        ("10 am", 600),
        ("17:45", 1065),
        ("", None),
        ("0", None),
        ("noon", None),
        (None, None),
    ],
)
def test_parse_time(text, minutes):
    assert directory.parse_time(text) == minutes


def test_loads_usable_records_and_skips_the_rest(conn):
    pantry_count, slot_count = load(conn)
    # Echo has no street address, so it is skipped.
    assert pantry_count == 4
    # Alpha repeats its Saturday slot in slot 2; the copy is dropped.
    assert slot_count == 5
    names = set(conn.execute(select(pantries.c.name)).scalars())
    assert "Test Pantry Echo (no address)" not in names


def test_parses_slot_details(conn):
    load(conn)
    row = conn.execute(
        select(pantries, pantry_hours)
        .join(pantry_hours, pantry_hours.c.pantry_id == pantries.c.id)
        .where(pantries.c.agency_ref == "TEST-B")
    ).one()
    assert row.zip == "20743"  # ZIP+4 trimmed
    assert row.weekday == 5  # Saturday
    assert (row.start_min, row.end_min) == (600, 720)
    assert row.frequency == "2nd and 4th of the Month"
    assert row.appointment_only is True
    assert row.requirements == "Photo ID"
    assert row.residents_only == "Prince George's County residents"
    assert row.notes is None  # the source's "0" means empty


def test_reimport_replaces_instead_of_duplicating(conn):
    load(conn)
    load(conn)
    assert conn.execute(select(func.count()).select_from(pantries)).scalar_one() == 4
    latest = directory.latest_import(conn)
    assert latest.pantry_count == 4
    assert latest.pulled_at == datetime(2026, 12, 8, 12, 0)


def test_arcgis_error_is_reported():
    with pytest.raises(RuntimeError):
        directory.features_from_pages([{"error": {"code": 400, "message": "bad"}}])


def test_import_command_reads_a_saved_file(tmp_path, monkeypatch, capsys):
    from app.cli import import_pantries_main

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    import_pantries_main(["--file", str(SAMPLE)])
    assert "Loaded 4 pantries with 5 distribution slots" in capsys.readouterr().out
