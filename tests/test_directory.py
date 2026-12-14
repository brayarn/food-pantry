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


def _thursday(*slots):
    attrs = {"agency_ref": "X", "name": "X", "address1": "1 Main St"}
    for i, (start, end, frequency) in enumerate(slots, start=1):
        attrs.update({f"Thursday_start{i}": start, f"Thursday_end{i}": end,
                      f"Thursday_Frequency{i}": frequency})
    return directory.parse_record(attrs)[1]


def test_repeated_slot_with_blank_frequency_is_merged():
    # Seen in the real data: slot 2 repeats slot 1's hours with no frequency.
    slots = _thursday(("9:00 AM", "3:00 PM", "Every week"), ("9:00 AM", "3:00 PM", None))
    assert [(s["start_min"], s["frequency"]) for s in slots] == [(540, "Every week")]
    # The other way round keeps the copy that has a frequency.
    slots = _thursday(("9:00 AM", "3:00 PM", None), ("9:00 AM", "3:00 PM", "Every week"))
    assert [(s["start_min"], s["frequency"]) for s in slots] == [(540, "Every week")]


def test_same_hours_with_different_frequencies_are_kept():
    slots = _thursday(("9:00 AM", "11:00 AM", "1st of the Month"), ("9:00 AM", "11:00 AM", "3rd of the Month"))
    assert [s["frequency"] for s in slots] == ["1st of the Month", "3rd of the Month"]
