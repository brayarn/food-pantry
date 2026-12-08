"""The volunteer's workflow: search the directory, then write referral sheets."""

import logging
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.engine import Engine

from app import directory, sheets
from app.accounts import User
from app.deps import current_user, get_engine, templates
from app.llm import ModelUnavailable, build_messages, check_output
from app.search import WEEKDAYS, SearchError, search, validate_query

log = logging.getLogger("app.referrals")

router = APIRouter()


def today_for(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.settings.timezone)).date()


def _home(request: Request, engine: Engine, user: User, *, form=None, error=None, status_code=200):
    with engine.connect() as conn:
        latest = directory.latest_import(conn)
    today = today_for(request)
    form = form or {"area": "", "day": str(today.weekday()), "start": "09:00", "end": "12:00"}
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "user": user,
            "latest": latest,
            "attribution": directory.ATTRIBUTION,
            "weekdays": WEEKDAYS,
            "form": form,
            "error": error,
        },
        status_code=status_code,
    )


@router.get("/", response_class=HTMLResponse)
def home(
    request: Request,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    return _home(request, engine, user)


@router.get("/search", response_class=HTMLResponse)
def search_page(
    request: Request,
    area: str = "",
    day: str = "",
    start: str = "",
    end: str = "",
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    form = {"area": area, "day": day, "start": start, "end": end}
    try:
        result, latest = _run_search(request, engine, form)
    except SearchError as exc:
        return _home(request, engine, user, form=form, error=str(exc), status_code=400)
    return _results(request, user, result, latest, form)


def _run_search(request: Request, engine: Engine, form: dict):
    area, weekday, start_min, end_min = validate_query(
        form["area"], form["day"], form["start"], form["end"]
    )
    settings = request.app.state.settings
    with engine.connect() as conn:
        result = search(
            conn, area, weekday, start_min, end_min,
            settings.search_radius_miles, today_for(request),
        )
        latest = directory.latest_import(conn)
    return result, latest


def _results(request, user, result, latest, form, *, error=None, status_code=200):
    return templates.TemplateResponse(
        request,
        "search.html",
        {
            "user": user,
            "result": result,
            "form": form,
            "latest": latest,
            "attribution": directory.ATTRIBUTION,
            "radius": request.app.state.settings.search_radius_miles,
            "error": error,
        },
        status_code=status_code,
    )


@router.post("/sheets")
def create_sheet(
    request: Request,
    area: Annotated[str, Form()],
    day: Annotated[str, Form()],
    start: Annotated[str, Form()],
    end: Annotated[str, Form()],
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    """Search again on the server, ask the model to write it up, and save it."""
    form = {"area": area, "day": day, "start": start, "end": end}
    try:
        result, latest = _run_search(request, engine, form)
    except SearchError as exc:
        return _home(request, engine, user, form=form, error=str(exc), status_code=400)
    if not result.matches:
        return _results(request, user, result, latest, form,
                        error="There are no pantries to write about.", status_code=400)

    try:
        generation = request.app.state.writer.write(build_messages(result))
    except ModelUnavailable:
        return _results(
            request, user, result, latest, form,
            error="The model server is not responding, so no sheet was written. "
                  "The pantries above are still correct; try again in a minute.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    problems = check_output(generation.text, result)
    log.info(
        "sheet for user %s: %d ms, %s tokens, %d check problems",
        user.id, generation.latency_ms, generation.completion_tokens, len(problems),
    )
    with engine.begin() as conn:
        sheet_id = sheets.create_sheet(
            conn, user.id, result, generation, problems,
            latest.pulled_at if latest else None,
        )
    return RedirectResponse(f"/sheets/{sheet_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/sheets", response_class=HTMLResponse)
def list_sheets(
    request: Request,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    with engine.connect() as conn:
        saved = sheets.list_sheets(conn, user.id)
    return templates.TemplateResponse(request, "sheets.html", {"user": user, "sheets": saved})


@router.get("/sheets/{sheet_id}", response_class=HTMLResponse)
def view_sheet(
    request: Request,
    sheet_id: int,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    with engine.connect() as conn:
        sheet = sheets.get_sheet(conn, user.id, sheet_id)
    if sheet is None:
        # Same answer whether the sheet is missing or someone else's.
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sheet not found")
    return templates.TemplateResponse(
        request, "sheet.html",
        {"user": user, "sheet": sheet, "attribution": directory.ATTRIBUTION},
    )


@router.post("/sheets/{sheet_id}/delete")
def delete_sheet(
    sheet_id: int,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    with engine.begin() as conn:
        if not sheets.delete_sheet(conn, user.id, sheet_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sheet not found")
    return RedirectResponse("/sheets", status_code=status.HTTP_303_SEE_OTHER)
