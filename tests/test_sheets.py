"""Drafting, reviewing, saving, and retrieving referral sheets, including the
spec's persistence and isolation checks."""

import pytest
from sqlalchemy import func, select

from app import accounts
from app.db import referral_sheets, sheet_drafts
from app.limiter import LimitedWriter
from app.main import create_app
from tests.helpers import FakeWriter, browser, load_sample, login

QUERY = {"area": "20747", "day": "5", "start": "09:00", "end": "12:00"}
CLEAN_NOTE = "Go to Test Pantry Alpha on Saturday at 9:00 AM."
WRONG_PHONE = "Call Test Pantry Alpha at (555) 010-9999."


@pytest.fixture
def writer(app):
    with app.state.engine.begin() as conn:
        load_sample(conn)
    app.state.writer = FakeWriter(text=CLEAN_NOTE)
    return app.state.writer


def signed_in(app, username="alice", password="alice password"):
    client = browser(app)
    login(client, username, password)
    return client


def make_draft(client) -> str:
    response = client.post("/sheets", data=QUERY)
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/drafts/")
    return response.headers["location"]


def save(client, draft_url, text, confirm=False):
    data = {"text": text, **({"confirm": "yes"} if confirm else {})}
    return client.post(f"{draft_url}/save", data=data)


def make_sheet(client, text=CLEAN_NOTE) -> str:
    response = save(client, make_draft(client), text)
    assert response.status_code == 303, response.text
    return response.headers["location"]


def count(app, table) -> int:
    with app.state.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar_one()


def test_the_model_note_is_a_draft_until_saved(app, writer):
    client = signed_in(app)
    draft_url = make_draft(client)
    page = client.get(draft_url)
    assert page.status_code == 200
    assert f">{CLEAN_NOTE}</textarea>" in page.text
    assert "The check found no problems" in page.text
    assert "(555) 010-0202" in page.text  # directory details shown for comparison
    assert count(app, referral_sheets) == 0
    assert draft_url not in client.get("/sheets").text
    # The model only saw the matching pantries.
    prompt = writer.calls[0][-1]["content"]
    assert "Test Pantry Bravo" in prompt and "Test Pantry Delta" not in prompt


def test_saving_an_unedited_clean_note(app, writer):
    client = signed_in(app)
    page = client.get(make_sheet(client))
    assert page.status_code == 200
    assert CLEAN_NOTE in page.text
    assert "saved as the model wrote it" in page.text
    assert "1234 ms" in page.text


def test_flagged_note_can_be_fixed_before_saving(app, writer):
    writer.text = WRONG_PHONE
    client = signed_in(app)
    draft_url = make_draft(client)
    page = client.get(draft_url)
    assert "Phone number (555) 010-9999 is not in the directory." in page.text

    # Saving it unchanged without confirming is refused, and nothing is saved.
    refused = save(client, draft_url, WRONG_PHONE)
    assert refused.status_code == 400
    assert "still has the problems below" in refused.text
    assert count(app, referral_sheets) == 0

    # The volunteer corrects the number; the fixed note saves without a warning.
    fixed = "Call Test Pantry Alpha at (555) 010-0101."
    sheet = client.get(save(client, draft_url, fixed).headers["location"])
    assert fixed in sheet.text
    assert "Saved with problems" not in sheet.text
    assert "Reviewed and edited by the volunteer" in sheet.text
    assert WRONG_PHONE in sheet.text  # the model's original, under "show what the model wrote"


def test_confirmed_problems_are_saved_with_a_warning(app, writer):
    writer.text = WRONG_PHONE
    client = signed_in(app)
    response = save(client, make_draft(client), WRONG_PHONE, confirm=True)
    assert response.status_code == 303
    sheet = client.get(response.headers["location"])
    assert "Saved with problems the volunteer confirmed checking" in sheet.text


def test_an_empty_note_is_refused(app, writer):
    client = signed_in(app)
    assert save(client, make_draft(client), "   ").status_code == 400
    assert count(app, referral_sheets) == 0


def test_a_saved_draft_cannot_be_saved_twice(app, writer):
    client = signed_in(app)
    draft_url = make_draft(client)
    first = save(client, draft_url, CLEAN_NOTE).headers["location"]
    again = save(client, draft_url, "Something else entirely.")
    assert again.headers["location"] == first
    assert client.get(draft_url).headers["location"] == first
    assert count(app, referral_sheets) == 1


def test_discarding_a_draft(app, writer):
    client = signed_in(app)
    draft_url = make_draft(client)
    assert client.post(f"{draft_url}/discard").status_code == 303
    assert client.get(draft_url).status_code == 404
    assert count(app, sheet_drafts) == 0


def test_model_outage_creates_no_draft(app, writer):
    writer.fail = True
    client = signed_in(app)
    response = client.post("/sheets", data=QUERY)
    assert response.status_code == 503
    assert "model server is not responding" in response.text
    assert "Test Pantry Alpha" in response.text  # search results still shown
    assert count(app, sheet_drafts) == 0


def test_no_matches_means_no_model_call(app, writer):
    client = signed_in(app)
    response = client.post("/sheets", data={**QUERY, "area": "20001"})
    assert response.status_code == 400
    assert writer.calls == []


def test_drafts_and_sheets_require_sign_in(app, writer):
    assert browser(app).post("/sheets", data=QUERY).status_code == 401
    assert browser(app).get("/sheets").status_code == 303
    draft_url = make_draft(signed_in(app))
    assert browser(app).get(draft_url).status_code == 303
    assert browser(app).post(f"{draft_url}/save", data={"text": "x"}).status_code == 401
    assert len(writer.calls) == 1


def test_saved_sheet_survives_logout_and_app_restart(app, writer):
    client = signed_in(app)
    url = make_sheet(client)
    client.post("/logout")

    # A new app process on the same database, as after `docker compose restart`.
    restarted = create_app(app.state.settings)
    restarted.state.writer = FakeWriter()
    fresh = signed_in(restarted)
    page = fresh.get(url)
    assert page.status_code == 200
    assert CLEAN_NOTE in page.text
    assert url in fresh.get("/sheets").text
    restarted.state.engine.dispose()


def test_another_account_cannot_touch_drafts_or_sheets(app, writer):
    alice = signed_in(app)
    draft_url = make_draft(alice)
    sheet_url = make_sheet(alice)

    with app.state.engine.begin() as conn:
        accounts.create_user(conn, "bob", "bob password", "user")
    bob = signed_in(app, "bob", "bob password")
    assert bob.get(draft_url).status_code == 404
    assert save(bob, draft_url, "Bob's text").status_code == 404
    assert bob.post(f"{draft_url}/discard").status_code == 404
    assert bob.get(sheet_url).status_code == 404
    assert sheet_url not in bob.get("/sheets").text
    assert bob.post(f"{sheet_url}/delete").status_code == 404
    # Alice's work is untouched.
    assert alice.get(draft_url).status_code == 200
    assert alice.get(sheet_url).status_code == 200


def test_owner_can_delete_a_sheet_and_its_draft(app, writer):
    client = signed_in(app)
    url = make_sheet(client)
    assert client.post(f"{url}/delete").status_code == 303
    assert client.get(url).status_code == 404
    assert count(app, sheet_drafts) == 0


def test_deleting_an_account_deletes_its_drafts_and_sheets(app, writer):
    client = signed_in(app)
    make_sheet(client)
    make_draft(client)
    with app.state.engine.begin() as conn:
        alice_id = conn.execute(
            select(accounts.users.c.id).where(accounts.users.c.username == "alice")
        ).scalar_one()
        accounts.delete_user(conn, alice_id)
    assert count(app, referral_sheets) == 0
    assert count(app, sheet_drafts) == 0


def test_a_full_model_turns_requests_away_with_a_clear_message(app, writer):
    limited = LimitedWriter(writer, max_concurrent=1, wait_seconds=0.01)
    app.state.writer = limited
    limited._slots.acquire()  # someone else's note is being written
    try:
        response = signed_in(app).post("/sheets", data=QUERY)
    finally:
        limited._slots.release()
    assert response.status_code == 503
    assert response.headers["retry-after"] == "60"
    assert "The model is busy writing 1 other notes" in response.text
    assert "Test Pantry Alpha" in response.text  # search results still shown
    assert writer.calls == []
    assert count(app, sheet_drafts) == 0


def test_client_needs_carry_through_to_the_note(app, writer):
    client = signed_in(app)
    response = client.post("/sheets", data={**QUERY, "need": "delivery"})
    assert response.status_code == 303
    prompt = writer.calls[0][-1]["content"]
    assert "home delivery" in prompt and "Test Pantry Alpha" not in prompt
    draft = client.get(response.headers["location"])
    assert "Test Pantry Bravo" in draft.text


def test_saved_sheets_remind_about_allergies(app, writer):
    client = signed_in(app)
    assert "Food allergies or special diets" in client.get(make_sheet(client)).text
