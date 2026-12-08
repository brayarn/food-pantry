from datetime import date

import pytest

from app.llm import MAX_PANTRIES_IN_PROMPT, build_messages, check_output
from app.search import search
from tests.helpers import load_sample


@pytest.fixture
def result(conn):
    load_sample(conn)
    return search(conn, "20747", 5, 9 * 60, 12 * 60, radius_miles=3.0, today=date(2026, 12, 8))


def test_prompt_carries_only_directory_facts(result):
    system, user = build_messages(result)
    assert system["role"] == "system" and "ONLY the facts" in system["content"]
    text = user["content"]
    assert "Saturday 9:00 AM to 12:00 PM, near 20747" in text
    assert "Test Pantry Bravo, 200 Sample St, Capitol Heights, MD 20743" in text
    assert "Phone (555) 010-0202" in text
    assert "Next dates: Saturday, December 12 and Saturday, December 26" in text
    assert "Appointment required. Bring: Photo ID." in text
    assert "Test Pantry Charlie" not in text  # not a match


def test_prompt_is_capped(result):
    result.matches = result.matches * 3
    user = build_messages(result)[1]["content"]
    assert f"{MAX_PANTRIES_IN_PROMPT}. " in user
    assert f"{MAX_PANTRIES_IN_PROMPT + 1}. " not in user


def test_faithful_note_passes(result):
    note = (
        "Go to Test Pantry Bravo on Saturday, December 12 from 10:00 AM to 12 p.m. "
        "Call 555-010-0202 to book an appointment and bring a photo ID."
    )
    assert check_output(note, result) == []


@pytest.mark.parametrize(
    "note, problem",
    [
        ("Try Test Pantry Alpha. Call (555) 010-9999 first.", "Phone number (555) 010-9999"),
        ("Test Pantry Alpha opens at 8:30 am.", "Time 8:30 AM"),
        ("Go to the pantry on Saturday.", "does not name any"),
        ("   ", "no text"),
    ],
)
def test_unfaithful_notes_are_flagged(result, note, problem):
    problems = check_output(note, result)
    assert any(problem in p for p in problems), problems
