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
    assert "Next open dates: Saturday, December 12 and Saturday, December 26" in text
    assert "Appointment required. Bring: Photo ID." in text
    assert "No appointment needed." in text  # Alpha
    assert "no placeholders" in system["content"]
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


@pytest.mark.parametrize(
    "note, problem",
    [
        ("Dear [Client's Name], go to Test Pantry Alpha.", "Contains a placeholder: [Client's Name]"),
        # Alpha runs on the 1st of the month and Bravo on the 2nd and 4th.
        ("Test Pantry Alpha is open every Saturday.", "Says every Saturday"),
        ("Test Pantry Alpha is open Saturdays from 9:00 AM.", "Says every Saturday"),
        ("Test Pantry Alpha hands out food weekly.", "Says weekly"),
        ("The client can pick up food on Saturday. Test Pantry Alpha.", "Repeats the prompt"),
    ],
)
def test_invented_details_are_flagged(result, note, problem):
    problems = check_output(note, result)
    assert any(problem in p for p in problems), problems


def test_appointment_claims_follow_the_directory(conn):
    load_sample(conn)
    # Only Alpha matches Tuesday evening, and it needs no appointment.
    tuesday = search(conn, "20747", 1, 17 * 60, 19 * 60, radius_miles=3.0, today=date(2026, 12, 8))
    flagged = check_output("Book an appointment at Test Pantry Alpha.", tuesday)
    assert any("Mentions an appointment" in p for p in flagged)
    assert check_output("Test Pantry Alpha needs no appointment.", tuesday) == []
    assert check_output("You do not need an appointment at Test Pantry Alpha.", tuesday) == []


def test_weekly_claims_pass_when_true(conn):
    load_sample(conn)
    tuesday = search(conn, "20747", 1, 17 * 60, 19 * 60, radius_miles=3.0, today=date(2026, 12, 8))
    note = "Test Pantry Alpha is open every Tuesday from 5:00 PM to 7:00 PM."
    assert check_output(note, tuesday) == []
    # Right day, but the times belong to no weekly slot.
    wrong = check_output("Test Pantry Alpha is open every Tuesday from 9:00 AM.", tuesday)
    assert any("Says every Tuesday" in p for p in wrong)
