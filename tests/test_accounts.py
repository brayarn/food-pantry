from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app import accounts
from app.db import sessions, users, utcnow
from app.security import ValidationError, hash_session_token


def test_password_is_stored_hashed(conn):
    accounts.create_user(conn, "alice", "correct horse", "user")
    stored = conn.execute(select(users.c.password_hash)).scalar_one()
    assert stored != "correct horse"
    assert stored.startswith("$2")  # bcrypt


def test_authenticate_accepts_right_password_only(conn):
    accounts.create_user(conn, "alice", "correct horse", "user")
    assert accounts.authenticate(conn, "alice", "correct horse") is not None
    assert accounts.authenticate(conn, "ALICE ", "correct horse") is not None
    assert accounts.authenticate(conn, "alice", "wrong password") is None
    assert accounts.authenticate(conn, "nobody", "correct horse") is None


def test_usernames_are_unique_after_normalizing(conn):
    accounts.create_user(conn, "alice", "correct horse", "user")
    with pytest.raises(accounts.UsernameTaken):
        accounts.create_user(conn, " Alice", "another pass", "user")


@pytest.mark.parametrize("name", ["ab", "has space", "x" * 33, "semi;colon"])
def test_bad_usernames_are_rejected(conn, name):
    with pytest.raises(ValidationError):
        accounts.create_user(conn, name, "correct horse", "user")


def test_short_password_is_rejected(conn):
    with pytest.raises(ValidationError):
        accounts.create_user(conn, "alice", "short", "user")


def test_session_token_is_stored_hashed(conn):
    user = accounts.create_user(conn, "alice", "correct horse", "user")
    token = accounts.create_session(conn, user.id, ttl_hours=1)
    stored = conn.execute(select(sessions.c.token_hash)).scalar_one()
    assert stored == hash_session_token(token)
    assert stored != token


def test_valid_session_returns_its_user(conn):
    user = accounts.create_user(conn, "alice", "correct horse", "user")
    token = accounts.create_session(conn, user.id, ttl_hours=1)
    assert accounts.user_for_session(conn, token).username == "alice"
    assert accounts.user_for_session(conn, "made-up-token") is None
    assert accounts.user_for_session(conn, None) is None


def test_revoked_session_stops_working(conn):
    user = accounts.create_user(conn, "alice", "correct horse", "user")
    token = accounts.create_session(conn, user.id, ttl_hours=1)
    accounts.revoke_session(conn, token)
    assert accounts.user_for_session(conn, token) is None


def test_expired_session_stops_working(conn):
    user = accounts.create_user(conn, "alice", "correct horse", "user")
    token = accounts.create_session(conn, user.id, ttl_hours=1)
    conn.execute(update(sessions).values(expires_at=utcnow() - timedelta(minutes=1)))
    assert accounts.user_for_session(conn, token) is None


def test_deleting_a_user_ends_their_sessions(conn):
    user = accounts.create_user(conn, "alice", "correct horse", "user")
    token = accounts.create_session(conn, user.id, ttl_hours=1)
    assert accounts.delete_user(conn, user.id) is True
    assert accounts.user_for_session(conn, token) is None
    assert accounts.authenticate(conn, "alice", "correct horse") is None
    assert conn.execute(select(sessions)).first() is None


def test_admin_exists(conn):
    assert accounts.admin_exists(conn) is False
    accounts.create_user(conn, "boss", "correct horse", "admin")
    assert accounts.admin_exists(conn) is True
