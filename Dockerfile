# The web app image (Lecture 5: a slim Python base with uv copied in).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first, so code changes don't reinstall them on every build.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project

COPY app ./app
RUN uv sync --locked --no-dev

# Run as an unprivileged user, not root.
RUN useradd --create-home --shell /usr/sbin/nologin appuser
USER appuser

# The project's commands (serve, init-db, create-admin, import-pantries,
# latency-report) are on PATH, e.g. `docker compose exec app create-admin`.
ENV PATH="/app/.venv/bin:${PATH}" \
    HOST=0.0.0.0 \
    PORT=8000

EXPOSE 8000

# Create any missing tables, then start the server.
CMD ["sh", "-c", "init-db && serve"]
