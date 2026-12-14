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
    session_ttl_hours: int = 8
    cookie_secure: bool = False
    # Pantries farther than this from the searched area are left out.
    search_radius_miles: float = 3.0
    # "Today" for working out a pantry's next dates.
    timezone: str = "America/New_York"
    # The vLLM server's OpenAI-compatible API, on its private address.
    vllm_base_url: str = "http://localhost:8000/v1"
    vllm_api_key: str = ""
    vllm_model: str = "Qwen/Qwen2.5-0.5B-Instruct"
    vllm_timeout_seconds: float = 120.0
    vllm_max_tokens: int = 250
    # At most this many model requests at once; others wait (see app/limiter.py).
    vllm_max_concurrent: int = 20
    vllm_queue_wait_seconds: float = 60.0


def get_settings() -> Settings:
    load_dotenv()
    env = os.environ.get
    return Settings(
        database_url=env("DATABASE_URL", "sqlite:///./pantry.db"),
        session_ttl_hours=int(env("SESSION_TTL_HOURS", "8")),
        # Set COOKIE_SECURE=true once the site is served over HTTPS.
        cookie_secure=_bool(env("COOKIE_SECURE"), False),
        search_radius_miles=float(env("SEARCH_RADIUS_MILES", "3")),
        timezone=env("APP_TIMEZONE", "America/New_York"),
        vllm_base_url=env("VLLM_BASE_URL", "http://localhost:8000/v1"),
        vllm_api_key=env("VLLM_API_KEY", ""),
        vllm_model=env("VLLM_MODEL", "Qwen/Qwen2.5-0.5B-Instruct"),
        vllm_timeout_seconds=float(env("VLLM_TIMEOUT_SECONDS", "120")),
        vllm_max_tokens=int(env("VLLM_MAX_TOKENS", "250")),
        vllm_max_concurrent=int(env("VLLM_MAX_CONCURRENT", "20")),
        vllm_queue_wait_seconds=float(env("VLLM_QUEUE_WAIT_SECONDS", "60")),
    )
