"""Account management. Every route here requires the admin role on the server.

Hiding the link from regular users is not the protection: `require_admin`
rejects their requests with 403 even if they post to these URLs directly.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.engine import Engine

from app import accounts
from app.accounts import User
from app.deps import get_engine, require_admin, templates
from app.security import ValidationError

router = APIRouter(prefix="/admin")


def _page(request: Request, engine: Engine, admin: User, *, error=None, notice=None, status_code=200):
    with engine.connect() as conn:
        users = accounts.list_users(conn)
    return templates.TemplateResponse(
        request,
        "admin_users.html",
        {"user": admin, "users": users, "error": error, "notice": notice},
        status_code=status_code,
    )


@router.get("/users", response_class=HTMLResponse)
def list_accounts(
    request: Request,
    notice: str | None = None,
    admin: User = Depends(require_admin),
    engine: Engine = Depends(get_engine),
):
    return _page(request, engine, admin, notice=notice)


@router.post("/users")
def create_account(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
    admin: User = Depends(require_admin),
    engine: Engine = Depends(get_engine),
):
    try:
        with engine.begin() as conn:
            # Admins create regular accounts only; the one admin comes from create-admin.
            created = accounts.create_user(conn, username, password, "user")
    except ValidationError as exc:
        return _page(request, engine, admin, error=str(exc), status_code=400)
    except accounts.UsernameTaken:
        return _page(request, engine, admin, error="That username is taken.", status_code=409)
    return RedirectResponse(
        f"/admin/users?notice=Created+account+{created.username}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/users/{user_id}/delete")
def delete_account(
    user_id: int,
    admin: User = Depends(require_admin),
    engine: Engine = Depends(get_engine),
):
    with engine.begin() as conn:
        target = accounts.get_user(conn, user_id)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such account")
        if target.is_admin:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Admin accounts cannot be deleted here")
        accounts.delete_user(conn, user_id)
    return RedirectResponse(
        f"/admin/users?notice=Deleted+account+{target.username}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
