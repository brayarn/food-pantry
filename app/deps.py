"""Shared request helpers: database access, the signed-in user, templates.

Protected routes depend on `current_user`, which reads the session cookie and
checks it against the database on every request (Lecture 14). The user ID is
always taken from the session, never from the browser.
"""

from pathlib import Path

from fastapi import Depends, HTTPException, Request, status
from fastapi.templating import Jinja2Templates
from sqlalchemy.engine import Engine

from app import accounts
from app.accounts import User

SESSION_COOKIE = "session_token"

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


class NotAuthenticated(Exception):
    """No valid session: pages redirect to /login, other requests get 401."""


def get_engine(request: Request) -> Engine:
    return request.app.state.engine


def current_user(request: Request, engine: Engine = Depends(get_engine)) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    with engine.connect() as conn:
        user = accounts.user_for_session(conn, token)
    if user is None:
        raise NotAuthenticated()
    return user


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Admins only")
    return user
