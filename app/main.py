"""FastAPI application factory and the `uv run serve` entry point."""

import logging
import os

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse, RedirectResponse

from app.config import Settings, get_settings
from app.db import make_engine
from app.deps import SESSION_COOKIE, NotAuthenticated
from app.limiter import LimitedWriter
from app.llm import VLLMWriter
from app.routes import admin, auth, referrals


# Log at INFO so each model call's latency shows in `docker compose logs app`.
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="Pantry Referral Guide")
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.writer = LimitedWriter(
        VLLMWriter(
            base_url=settings.vllm_base_url,
            api_key=settings.vllm_api_key,
            model=settings.vllm_model,
            timeout=settings.vllm_timeout_seconds,
            max_tokens=settings.vllm_max_tokens,
        ),
        max_concurrent=settings.vllm_max_concurrent,
        wait_seconds=settings.vllm_queue_wait_seconds,
    )

    @app.exception_handler(NotAuthenticated)
    def not_authenticated(request: Request, _exc: NotAuthenticated):
        # A person opening a page is sent to sign in; any other request
        # (a form post, curl, a script) is refused outright with 401.
        if request.method == "GET":
            response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
        else:
            response = JSONResponse(
                {"detail": "Sign in required"}, status_code=status.HTTP_401_UNAUTHORIZED
            )
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(referrals.router)
    return app


app = create_app()


def serve() -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )
