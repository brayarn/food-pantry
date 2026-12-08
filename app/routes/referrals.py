"""The volunteer's workflow: search the directory, then write referral sheets."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.engine import Engine

from app import directory
from app.accounts import User
from app.deps import current_user, get_engine, templates
from app.search import WEEKDAYS, SearchError, search, validate_query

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
        area, weekday, start_min, end_min = validate_query(area, day, start, end)
    except SearchError as exc:
        return _home(request, engine, user, form=form, error=str(exc), status_code=400)

    settings = request.app.state.settings
    with engine.connect() as conn:
        result = search(
            conn, area, weekday, start_min, end_min,
            settings.search_radius_miles, today_for(request),
        )
        latest = directory.latest_import(conn)
    return templates.TemplateResponse(
        request,
        "search.html",
        {
            "user": user,
            "result": result,
            "form": form,
            "latest": latest,
            "attribution": directory.ATTRIBUTION,
            "radius": settings.search_radius_miles,
        },
    )
