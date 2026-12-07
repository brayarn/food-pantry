import pytest

from app import accounts
from app.config import Settings
from app.db import init_db, make_engine
from app.main import create_app


@pytest.fixture
def engine(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def conn(engine):
    with engine.begin() as connection:
        yield connection


@pytest.fixture
def app(tmp_path):
    """The web app on a fresh database with one admin (boss) and one user (alice)."""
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
