"""The volunteer's workflow: search the directory, then write referral sheets."""

import logging
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.engine import Engine

from app import directory, sheets
from app.accounts import User
from app.deps import current_user, get_engine, templates
from app.limiter import ModelBusy
from app.llm import ModelUnavailable, build_messages, check_output
from app.search import NEEDS, WEEKDAYS, SearchError, clean_needs, search, validate_query

log = logging.getLogger("app.referrals")

router = APIRouter()


def today_for(request: Request) -> date:
    return datetime.now(ZoneInfo(request.app.state.settings.timezone)).date()


def _home(request: Request, engine: Engine, user: User, *, form=None, error=None, status_code=200):
    with engine.connect() as conn:
        latest = directory.latest_import(conn)
    today = today_for(request)
    form = form or {"area": "", "day": str(today.weekday()), "start": "09:00", "end": "12:00", "needs": ()}
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "user": user,
            "latest": latest,
            "attribution": directory.ATTRIBUTION,
            "weekdays": WEEKDAYS,
            "needs_options": NEEDS,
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
    need: Annotated[list[str], Query()] = [],
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    form = {"area": area, "day": day, "start": start, "end": end, "needs": clean_needs(need)}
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
            needs=form.get("needs", ()),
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
            "needs_options": NEEDS,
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
    need: Annotated[list[str], Form()] = [],
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    """Search again on the server, ask the model for a note, and open it for review."""
    form = {"area": area, "day": day, "start": start, "end": end, "needs": clean_needs(need)}
    try:
        result, latest = _run_search(request, engine, form)
    except SearchError as exc:
        return _home(request, engine, user, form=form, error=str(exc), status_code=400)
    if not result.matches:
        return _results(request, user, result, latest, form,
                        error="There are no pantries to write about.", status_code=400)

    try:
        generation = request.app.state.writer.write(build_messages(result))
    except ModelBusy as exc:
        response = _results(
            request, user, result, latest, form,
            error=f"The model is busy writing {exc.limit} other notes right now, so no "
                  "note was written. The pantries above are still correct; try again "
                  "in a minute.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
        response.headers["Retry-After"] = "60"
        return response
    except ModelUnavailable:
        return _results(
            request, user, result, latest, form,
            error="The model server is not responding, so no sheet was written. "
                  "The pantries above are still correct; try again in a minute.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    problems = check_output(generation.text, result)
    log.info(
        "draft for user %s: %d ms, %s tokens, finish_reason=%s, %d check problems",
        user.id, generation.latency_ms, generation.completion_tokens,
        generation.finish_reason, len(problems),
    )
    with engine.begin() as conn:
        draft_id = sheets.create_draft(
            conn, user.id, result, generation, problems,
            latest.pulled_at if latest else None,
        )
    return RedirectResponse(f"/drafts/{draft_id}", status_code=status.HTTP_303_SEE_OTHER)


def _owned_draft(engine: Engine, user: User, draft_id: int) -> sheets.Draft:
    with engine.connect() as conn:
        draft = sheets.get_draft(conn, user.id, draft_id)
    if draft is None:
        # Same answer whether the draft is missing or someone else's.
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Draft not found")
    return draft


def _review_page(request, user, draft, *, text, problems, error=None, status_code=200):
    return templates.TemplateResponse(
        request, "draft.html",
        {"user": user, "draft": draft, "text": text, "problems": problems,
         "error": error, "attribution": directory.ATTRIBUTION,
         "max_chars": sheets.MAX_NOTE_CHARS},
        status_code=status_code,
    )


@router.get("/drafts/{draft_id}", response_class=HTMLResponse)
def review_draft(
    request: Request,
    draft_id: int,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    draft = _owned_draft(engine, user, draft_id)
    if draft.saved_sheet_id is not None:
        return RedirectResponse(f"/sheets/{draft.saved_sheet_id}", status_code=status.HTTP_303_SEE_OTHER)
    return _review_page(request, user, draft, text=draft.model_text, problems=draft.problems)


@router.post("/drafts/{draft_id}/save")
def save_draft(
    request: Request,
    draft_id: int,
    text: Annotated[str, Form()],
    confirm: Annotated[str | None, Form()] = None,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    """Re-check the reviewed text and save it as a sheet.

    If the check still finds problems, the volunteer must tick a box saying
    they have checked them before the sheet is saved.
    """
    draft = _owned_draft(engine, user, draft_id)
    if draft.saved_sheet_id is not None:
        return RedirectResponse(f"/sheets/{draft.saved_sheet_id}", status_code=status.HTTP_303_SEE_OTHER)
    text = text.strip()
    if not text:
        return _review_page(request, user, draft, text=text, problems=[],
                            error="The note is empty.", status_code=400)
    if len(text) > sheets.MAX_NOTE_CHARS:
        return _review_page(request, user, draft, text=text, problems=[],
                            error=f"Keep the note under {sheets.MAX_NOTE_CHARS} characters.",
                            status_code=400)

    problems = check_output(text, draft.search_result())
    if problems and not confirm:
        return _review_page(
            request, user, draft, text=text, problems=problems,
            error="The note still has the problems below. Fix them, or tick the box "
                  "to confirm you have checked them, then save again.",
            status_code=400,
        )
    with engine.begin() as conn:
        sheet_id = sheets.save_draft(conn, user.id, draft, text, problems)
    log.info("draft %s saved as sheet %s, edited=%s, %d problems left",
             draft.id, sheet_id, text != draft.model_text.strip(), len(problems))
    return RedirectResponse(f"/sheets/{sheet_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/drafts/{draft_id}/discard")
def discard_draft(
    draft_id: int,
    user: User = Depends(current_user),
    engine: Engine = Depends(get_engine),
):
    with engine.begin() as conn:
        if not sheets.discard_draft(conn, user.id, draft_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Draft not found")
    return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)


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
