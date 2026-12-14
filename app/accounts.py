"""Users and sessions in the database.

Every function takes an open SQLAlchemy connection so callers control the
transaction. Authorization (who may call what) is enforced in the routes.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from app.db import referral_sheets, sessions, sheet_drafts, users, utcnow
from app.security import (
    DUMMY_PASSWORD_HASH,
    hash_password,
    hash_session_token,
    new_session_token,
    normalize_username,
    validate_password,
    validate_username,
    verify_password,
)

ROLES = ("admin", "user")


class UsernameTaken(Exception):
    pass


@dataclass(frozen=True)
class User:
    id: int
    username: str
    role: str
    created_at: datetime

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def _user(row) -> User:
    return User(id=row.id, username=row.username, role=row.role, created_at=row.created_at)


def create_user(conn: Connection, username: str, password: str, role: str) -> User:
    if role not in ROLES:
        raise ValueError(f"unknown role: {role}")
    name = validate_username(username)
    validate_password(password)
    now = utcnow()
    try:
        result = conn.execute(
            insert(users).values(
                username=name,
                password_hash=hash_password(password),
                role=role,
                created_at=now,
            )
        )
    except IntegrityError as exc:
        raise UsernameTaken(name) from exc
    return User(id=result.inserted_primary_key[0], username=name, role=role, created_at=now)


def admin_exists(conn: Connection) -> bool:
    count = conn.execute(
        select(func.count()).select_from(users).where(users.c.role == "admin")
    ).scalar_one()
    return count > 0


def get_user(conn: Connection, user_id: int) -> User | None:
    row = conn.execute(select(users).where(users.c.id == user_id)).first()
    return _user(row) if row else None


def list_users(conn: Connection) -> list[User]:
    rows = conn.execute(select(users).order_by(users.c.role, users.c.username))
    return [_user(r) for r in rows]


def delete_user(conn: Connection, user_id: int) -> bool:
    """Delete a user and every session they hold. Returns False if not found."""
    # Delete dependents explicitly too, in case the database skips the cascade.
    conn.execute(delete(sessions).where(sessions.c.user_id == user_id))
    conn.execute(delete(sheet_drafts).where(sheet_drafts.c.user_id == user_id))
    conn.execute(delete(referral_sheets).where(referral_sheets.c.user_id == user_id))
    result = conn.execute(delete(users).where(users.c.id == user_id))
    return result.rowcount > 0


def authenticate(conn: Connection, username: str, password: str) -> User | None:
    """Return the user if the password matches, else None (same for unknown names)."""
    row = conn.execute(
        select(users).where(users.c.username == normalize_username(username))
    ).first()
    if row is None:
        verify_password(password, DUMMY_PASSWORD_HASH)
        return None
    if not verify_password(password, row.password_hash):
        return None
    return _user(row)


def create_session(conn: Connection, user_id: int, ttl_hours: int) -> str:
    """Store a new session and return the raw token for the cookie."""
    token = new_session_token()
    now = utcnow()
    conn.execute(
        insert(sessions).values(
            user_id=user_id,
            token_hash=hash_session_token(token),
            created_at=now,
            expires_at=now + timedelta(hours=ttl_hours),
        )
    )
    return token


def user_for_session(conn: Connection, token: str | None) -> User | None:
    """The signed-in user for a cookie token, or None if the session is not valid.

    Joining on users means a deleted account's sessions stop working at once.
    """
    if not token:
        return None
    row = conn.execute(
        select(users)
        .join(sessions, sessions.c.user_id == users.c.id)
        .where(
            sessions.c.token_hash == hash_session_token(token),
            sessions.c.revoked_at.is_(None),
            sessions.c.expires_at > utcnow(),
        )
    ).first()
    return _user(row) if row else None


def revoke_session(conn: Connection, token: str | None) -> None:
    if not token:
        return
    conn.execute(
        update(sessions)
        .where(sessions.c.token_hash == hash_session_token(token))
        .values(revoked_at=utcnow())
    )
