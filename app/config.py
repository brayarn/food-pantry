"""Settings read from environment variables.

Secrets (database password, vLLM API key) come from the environment or from a
local .env file that git ignores, never from the code (Lecture 14).
"""

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """Load KEY=value lines from a .env file without overriding real env vars."""
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    session_ttl_hours: int
    cookie_secure: bool


def get_settings() -> Settings:
    load_dotenv()
    return Settings(
        database_url=os.environ.get("DATABASE_URL", "sqlite:///./pantry.db"),
        session_ttl_hours=int(os.environ.get("SESSION_TTL_HOURS", "8")),
        # Set COOKIE_SECURE=true once the site is served over HTTPS.
        cookie_secure=_bool(os.environ.get("COOKIE_SECURE"), False),
    )
