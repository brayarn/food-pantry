"""The account-management checks from the project's verification steps."""

from sqlalchemy import func, select

from app.db import users
from app.deps import SESSION_COOKIE
from tests.helpers import browser, login


def user_count(app) -> int:
    with app.state.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(users)).scalar_one()


def user_id(app, username) -> int:
    with app.state.engine.connect() as conn:
        return conn.execute(select(users.c.id).where(users.c.username == username)).scalar_one()


def test_admin_creates_a_regular_account_that_can_sign_in(app):
    admin = browser(app)
    login(admin, "boss", "admin password")
    response = admin.post("/admin/users", data={"username": "carol", "password": "carol password"})
    assert response.status_code == 303

    carol = browser(app)  # a separate browser session
    assert login(carol, "carol", "carol password").status_code == 303
    assert "<span>carol</span>" in carol.get("/").text
    with app.state.engine.connect() as conn:
        role = conn.execute(select(users.c.role).where(users.c.username == "carol")).scalar_one()
    assert role == "user"


def test_regular_user_cannot_create_accounts(app):
    alice = browser(app)
    login(alice, "alice", "alice password")
    before = user_count(app)
    response = alice.post("/admin/users", data={"username": "mallory", "password": "mallory password"})
    assert response.status_code == 403
    assert user_count(app) == before


def test_regular_user_cannot_delete_accounts_or_see_the_list(app):
    alice = browser(app)
    login(alice, "alice", "alice password")
    assert alice.get("/admin/users").status_code == 403
    assert alice.post(f"/admin/users/{user_id(app, 'boss')}/delete").status_code == 403
    assert user_count(app) == 2


def test_signed_out_requests_cannot_manage_accounts(app):
    anonymous = browser(app)
    response = anonymous.post("/admin/users", data={"username": "mallory", "password": "mallory password"})
    assert response.status_code == 401
    assert user_count(app) == 2


def test_deleting_a_user_ends_their_session_and_login(app):
    alice = browser(app)
    login(alice, "alice", "alice password")
    assert alice.get("/").status_code == 200

    admin = browser(app)
    login(admin, "boss", "admin password")
    assert admin.post(f"/admin/users/{user_id(app, 'alice')}/delete").status_code == 303

    # Alice's existing session no longer works...
    assert alice.get("/").status_code == 303
    assert alice.post("/logout").status_code == 303
    # ...and a fresh login with her old credentials fails.
    fresh = browser(app)
    assert login(fresh, "alice", "alice password").status_code == 401
    assert SESSION_COOKIE not in fresh.cookies


def test_admin_accounts_cannot_be_deleted_from_the_page(app):
    admin = browser(app)
    login(admin, "boss", "admin password")
    assert admin.post(f"/admin/users/{user_id(app, 'boss')}/delete").status_code == 400
    assert user_count(app) == 2


def test_bad_or_duplicate_usernames_are_rejected(app):
    admin = browser(app)
    login(admin, "boss", "admin password")
    assert admin.post("/admin/users", data={"username": "x", "password": "long enough"}).status_code == 400
    assert admin.post("/admin/users", data={"username": "alice", "password": "long enough"}).status_code == 409
    assert user_count(app) == 2
