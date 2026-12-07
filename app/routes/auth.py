"""Sign in, sign out, and the signed-in home page."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.engine import Engine

from app import accounts
from app.accounts import User
from app.deps import SESSION_COOKIE, current_user, get_engine, templates

router = APIRouter()

# One message for every failure so it never reveals which usernames exist.
LOGIN_FAILED = "Invalid username or password."


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, engine: Engine = Depends(get_engine)):
    with engine.connect() as conn:
        if accounts.user_for_session(conn, request.cookies.get(SESSION_COOKIE)):
            return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request, "login.html", {"error": None})


@router.post("/login")
def login(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    engine: Engine = Depends(get_engine),
):
    settings = request.app.state.settings
    with engine.begin() as conn:
        user = accounts.authenticate(conn, username, password)
        if user is None:
            return templates.TemplateResponse(
                request,
                "login.html",
                {"error": LOGIN_FAILED, "username": username},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        # End any session this browser already had before starting a new one.
        accounts.revoke_session(conn, request.cookies.get(SESSION_COOKIE))
        token = accounts.create_session(conn, user.id, settings.session_ttl_hours)

    response = RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    return response


@router.post("/logout")
def logout(request: Request, engine: Engine = Depends(get_engine)):
    # Revoke on the server, not just in the browser, so a copied token dies too.
    with engine.begin() as conn:
        accounts.revoke_session(conn, request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/", response_class=HTMLResponse)
def home(request: Request, user: User = Depends(current_user)):
    return templates.TemplateResponse(request, "home.html", {"user": user})
