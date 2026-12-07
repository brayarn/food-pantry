"""Database schema and engine setup.

The tables are defined once with SQLAlchemy Core so the same code runs on
PostgreSQL (deployed) and SQLite (local runs and tests).
"""

from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
)
from sqlalchemy.engine import Engine

metadata = MetaData()

users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(32), nullable=False, unique=True),
    # bcrypt hash, never the raw password
    Column("password_hash", String(100), nullable=False),
    Column("role", String(10), nullable=False),
    Column("created_at", DateTime, nullable=False),
    CheckConstraint("role IN ('admin', 'user')", name="users_role_check"),
)

sessions = Table(
    "sessions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "user_id",
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    # SHA-256 of the cookie token; the raw token lives only in the browser
    Column("token_hash", String(64), nullable=False, unique=True),
    Column("created_at", DateTime, nullable=False),
    Column("expires_at", DateTime, nullable=False),
    Column("revoked_at", DateTime, nullable=True),
)


def utcnow() -> datetime:
    """Current UTC time without tzinfo, stored the same way in both databases."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def make_engine(database_url: str) -> Engine:
    if database_url.startswith("sqlite"):
        engine = create_engine(
            database_url, connect_args={"check_same_thread": False}
        )

        # SQLite ignores foreign keys (and ON DELETE CASCADE) unless asked.
        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine
    return create_engine(database_url, pool_pre_ping=True)


def init_db(engine: Engine) -> None:
    """Create any missing tables. Safe to run more than once."""
    metadata.create_all(engine)
