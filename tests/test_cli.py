from sqlalchemy import select

from app import accounts
from app.cli import create_admin
from app.db import users


def scripted(*answers):
    """A stand-in for input()/getpass() that replays the given answers."""
    it = iter(answers)
    return lambda _prompt: next(it)


def run(engine, *answers):
    messages = []
    replay = scripted(*answers)
    code = create_admin(engine, ask=replay, ask_secret=replay, out=messages.append)
    return code, messages


def test_creates_admin_with_hashed_password(engine):
    code, messages = run(engine, "boss", "correct horse", "correct horse")
    assert code == 0
    assert "Created admin account 'boss'." in messages
    with engine.connect() as conn:
        row = conn.execute(select(users)).one()
    assert row.role == "admin"
    assert row.password_hash != "correct horse"


def test_refuses_when_an_admin_exists(engine):
    with engine.begin() as conn:
        accounts.create_user(conn, "boss", "correct horse", "admin")
    code, messages = run(engine)  # must not prompt at all
    assert code == 1
    assert "already exists" in messages[0]
    with engine.connect() as conn:
        assert len(conn.execute(select(users)).all()) == 1


def test_retries_after_mismatched_passwords(engine):
    code, messages = run(
        engine,
        "boss", "correct horse", "typo horse",
        "boss", "correct horse", "correct horse",
    )
    assert code == 0
    assert "Passwords did not match. Try again." in messages


def test_gives_up_after_three_bad_attempts(engine):
    code, _ = run(engine, *(["boss", "short", "short"] * 3))
    assert code == 1
    with engine.connect() as conn:
        assert conn.execute(select(users)).first() is None
