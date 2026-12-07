import pytest
from fastapi.testclient import TestClient

from app import accounts
from app.config import Settings
from app.db import init_db
from app.deps import SESSION_COOKIE
from app.main import create_app
from app.routes.auth import LOGIN_FAILED


@pytest.fixture
def app(tmp_path):
    app = create_app(
        Settings(
            database_url=f"sqlite:///{tmp_path / 'web.db'}",
            session_ttl_hours=1,
            cookie_secure=False,
        )
    )
    init_db(app.state.engine)
    with app.state.engine.begin() as conn:
        accounts.create_user(conn, "boss", "admin password", "admin")
        accounts.create_user(conn, "alice", "alice password", "user")
    yield app
    app.state.engine.dispose()


def browser(app) -> TestClient:
    """A separate browser session with its own cookie jar."""
    return TestClient(app, follow_redirects=False)


def login(client: TestClient, username: str, password: str):
    return client.post("/login", data={"username": username, "password": password})


def test_pages_redirect_to_login_without_a_session(app):
    response = browser(app).get("/")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_sets_an_httponly_session_cookie(app):
    client = browser(app)
    response = login(client, "alice", "alice password")
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE}=")
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()
    home = client.get("/")
    assert home.status_code == 200
    assert "Welcome, alice" in home.text


def test_failed_logins_share_one_generic_message(app):
    wrong_password = login(browser(app), "alice", "not her password")
    unknown_user = login(browser(app), "nobody", "alice password")
    for response in (wrong_password, unknown_user):
        assert response.status_code == 401
        assert LOGIN_FAILED in response.text
        assert SESSION_COOKIE not in response.headers.get("set-cookie", "")


def test_logout_revokes_the_session_on_the_server(app):
    client = browser(app)
    login(client, "alice", "alice password")
    token = client.cookies[SESSION_COOKIE]
    assert client.post("/logout").status_code == 303

    # Replaying the old token (as if it had been copied) no longer works.
    replay = browser(app)
    replay.cookies.set(SESSION_COOKIE, token)
    assert replay.get("/").status_code == 303
    with app.state.engine.connect() as conn:
        assert accounts.user_for_session(conn, token) is None


def test_two_browsers_have_independent_sessions(app):
    admin, user = browser(app), browser(app)
    login(admin, "boss", "admin password")
    login(user, "alice", "alice password")
    user.post("/logout")
    assert admin.get("/").status_code == 200
    assert user.get("/").status_code == 303
