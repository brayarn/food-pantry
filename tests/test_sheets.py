"""Writing, saving, and retrieving referral sheets, including the spec's
persistence and isolation checks."""

import pytest
from sqlalchemy import func, select

from app import accounts
from app.db import referral_sheets
from app.main import create_app
from tests.helpers import FakeWriter, browser, load_sample, login

QUERY = {"area": "20747", "day": "5", "start": "09:00", "end": "12:00"}


@pytest.fixture
def writer(app):
    with app.state.engine.begin() as conn:
        load_sample(conn)
    app.state.writer = FakeWriter()
    return app.state.writer


def signed_in(app, username="alice", password="alice password"):
    client = browser(app)
    login(client, username, password)
    return client


def make_sheet(client) -> str:
    response = client.post("/sheets", data=QUERY)
    assert response.status_code == 303, response.text
    return response.headers["location"]


def sheet_count(app) -> int:
    with app.state.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(referral_sheets)).scalar_one()


def test_writing_a_sheet_saves_model_text_and_facts(app, writer):
    client = signed_in(app)
    url = make_sheet(client)
    page = client.get(url)
    assert page.status_code == 200
    assert "Go to Test Pantry Alpha on Saturday at 9:00 AM." in page.text
    # Contact details on the page come from the directory, not the model.
    assert "(555) 010-0202" in page.text
    assert "1234 ms" in page.text
    assert "Check before sharing" not in page.text
    # The model only saw the matching pantries.
    prompt = writer.calls[0][-1]["content"]
    assert "Test Pantry Bravo" in prompt and "Test Pantry Delta" not in prompt


def test_flagged_notes_carry_a_warning(app, writer):
    writer.text = "Call Test Pantry Alpha at (555) 010-9999."
    client = signed_in(app)
    page = client.get(make_sheet(client))
    assert "Check before sharing" in page.text
    assert "Phone number (555) 010-9999 is not in the directory." in page.text


def test_model_outage_saves_nothing(app, writer):
    writer.fail = True
    client = signed_in(app)
    response = client.post("/sheets", data=QUERY)
    assert response.status_code == 503
    assert "model server is not responding" in response.text
    assert "Test Pantry Alpha" in response.text  # search results still shown
    assert sheet_count(app) == 0


def test_no_matches_means_no_model_call(app, writer):
    client = signed_in(app)
    response = client.post("/sheets", data={**QUERY, "area": "20001"})
    assert response.status_code == 400
    assert writer.calls == []


def test_sheets_require_sign_in(app, writer):
    assert browser(app).post("/sheets", data=QUERY).status_code == 401
    assert browser(app).get("/sheets").status_code == 303
    assert writer.calls == []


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
    assert "Go to Test Pantry Alpha" in page.text
    assert url in fresh.get("/sheets").text
    restarted.state.engine.dispose()


def test_another_account_cannot_read_list_or_delete_a_sheet(app, writer):
    alice = signed_in(app)
    url = make_sheet(alice)

    with app.state.engine.begin() as conn:
        accounts.create_user(conn, "bob", "bob password", "user")
    bob = signed_in(app, "bob", "bob password")
    assert bob.get(url).status_code == 404
    assert url not in bob.get("/sheets").text
    assert bob.post(f"{url}/delete").status_code == 404
    assert alice.get(url).status_code == 200  # untouched


def test_owner_can_delete_a_sheet(app, writer):
    client = signed_in(app)
    url = make_sheet(client)
    assert client.post(f"{url}/delete").status_code == 303
    assert client.get(url).status_code == 404


def test_deleting_an_account_deletes_its_sheets(app, writer):
    make_sheet(signed_in(app))
    with app.state.engine.begin() as conn:
        alice_id = conn.execute(
            select(accounts.users.c.id).where(accounts.users.c.username == "alice")
        ).scalar_one()
        accounts.delete_user(conn, alice_id)
    assert sheet_count(app) == 0
