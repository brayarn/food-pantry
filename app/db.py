"""Database schema and engine setup.

The tables are defined once with SQLAlchemy Core so the same code runs on
PostgreSQL (deployed) and SQLite (local runs and tests).
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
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

# The pantry directory, replaced as a whole by each `uv run import-pantries`.
pantries = Table(
    "pantries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("agency_ref", String(64), nullable=False, unique=True),
    Column("name", Text, nullable=False),
    Column("address", Text, nullable=False),
    Column("city", Text),
    Column("state", String(20)),
    Column("county", Text),
    Column("zip", String(10), index=True),
    Column("phone", Text),
    Column("latitude", Float),
    Column("longitude", Float),
)

# One row per distribution slot: a pantry open Saturdays 9-11 has one row.
pantry_hours = Table(
    "pantry_hours",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "pantry_id",
        Integer,
        ForeignKey("pantries.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("weekday", Integer, nullable=False),  # 0 = Monday ... 6 = Sunday
    Column("start_min", Integer, nullable=False),  # minutes after midnight
    Column("end_min", Integer, nullable=False),
    Column("frequency", Text),
    Column("appointment_only", Boolean, nullable=False, default=False),
    Column("residents_only", Text),
    Column("requirements", Text),
    Column("notes", Text),
    Column("food_format", Text),
    Column("service_model", Text),
)

# A saved referral sheet. It keeps a copy of the facts it was written from, so
# it still reads correctly after the directory is refreshed.
referral_sheets = Table(
    "referral_sheets",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "user_id",
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("created_at", DateTime, nullable=False),
    Column("area", String(60), nullable=False),
    Column("weekday", Integer, nullable=False),
    Column("start_min", Integer, nullable=False),
    Column("end_min", Integer, nullable=False),
    Column("facts_json", Text, nullable=False),
    Column("model_text", Text, nullable=False),
    Column("model_name", String(200), nullable=False),
    Column("check_problems_json", Text, nullable=False),
    Column("latency_ms", Integer, nullable=False),
    Column("completion_tokens", Integer),
    Column("directory_pulled_at", DateTime),
)

# What the model wrote, before the volunteer reviews it. Saving a draft creates
# a referral_sheets row with the reviewed text and links it here, so the
# model's original wording is kept next to what the volunteer approved. A new
# table rather than new columns, because init-db only creates missing tables.
sheet_drafts = Table(
    "sheet_drafts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "user_id",
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("created_at", DateTime, nullable=False),
    Column("area", String(60), nullable=False),
    Column("weekday", Integer, nullable=False),
    Column("start_min", Integer, nullable=False),
    Column("end_min", Integer, nullable=False),
    Column("facts_json", Text, nullable=False),
    Column("model_text", Text, nullable=False),
    Column("model_name", String(200), nullable=False),
    Column("check_problems_json", Text, nullable=False),
    Column("latency_ms", Integer, nullable=False),
    Column("completion_tokens", Integer),
    Column("finish_reason", String(20)),
    Column("directory_pulled_at", DateTime),
    Column(
        "saved_sheet_id",
        Integer,
        ForeignKey("referral_sheets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    ),
    Column("saved_at", DateTime),
)

# When the directory was last pulled, so every page can show its age.
directory_imports = Table(
    "directory_imports",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source", String(500), nullable=False),
    Column("pulled_at", DateTime, nullable=False),
    Column("pantry_count", Integer, nullable=False),
    Column("slot_count", Integer, nullable=False),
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
