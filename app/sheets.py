"""Drafts and saved referral sheets.

The model's note is first stored as a draft. The volunteer reviews and edits
it, and only then saves it as a sheet. Every read, save, and delete is filtered
by the signed-in user's ID, which comes from the session, so one account can
never see or change another's drafts or sheets.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection

from app.db import referral_sheets, sheet_drafts, utcnow
from app.llm import Generation
from app.search import WEEKDAYS, Match, SearchResult, fmt_time

MAX_NOTE_CHARS = 4000


@dataclass
class Draft:
    id: int
    created_at: datetime
    area: str
    weekday: int
    start_min: int
    end_min: int
    matches: list[Match]
    model_text: str
    model_name: str
    problems: list[str]
    latency_ms: int
    completion_tokens: int | None
    directory_pulled_at: datetime | None
    saved_sheet_id: int | None

    @property
    def window(self) -> str:
        return f"{WEEKDAYS[self.weekday]} {fmt_time(self.start_min)} to {fmt_time(self.end_min)}"

    def search_result(self) -> SearchResult:
        """The facts the note was written from, for re-checking edited text."""
        return SearchResult(
            area=self.area, weekday=self.weekday, start_min=self.start_min,
            end_min=self.end_min, center_found=True, matches=self.matches,
        )


@dataclass
class Sheet:
    id: int
    created_at: datetime
    area: str
    weekday: int
    start_min: int
    end_min: int
    matches: list[Match]
    model_text: str  # the reviewed text that was saved
    model_name: str
    problems: list[str]  # problems still flagged in the saved text
    latency_ms: int
    completion_tokens: int | None
    directory_pulled_at: datetime | None
    original_text: str | None = None  # what the model wrote, if a draft was reviewed

    @property
    def window(self) -> str:
        return f"{WEEKDAYS[self.weekday]} {fmt_time(self.start_min)} to {fmt_time(self.end_min)}"

    @property
    def reviewed(self) -> bool:
        return self.original_text is not None

    @property
    def edited(self) -> bool:
        return self.reviewed and self.original_text.strip() != self.model_text.strip()


def _matches(facts_json: str) -> list[Match]:
    return [Match.from_dict(m) for m in json.loads(facts_json)]


def _draft(row) -> Draft:
    return Draft(
        id=row.id, created_at=row.created_at, area=row.area, weekday=row.weekday,
        start_min=row.start_min, end_min=row.end_min, matches=_matches(row.facts_json),
        model_text=row.model_text, model_name=row.model_name,
        problems=json.loads(row.check_problems_json), latency_ms=row.latency_ms,
        completion_tokens=row.completion_tokens, directory_pulled_at=row.directory_pulled_at,
        saved_sheet_id=row.saved_sheet_id,
    )


def _sheet(row, original_text: str | None = None) -> Sheet:
    return Sheet(
        id=row.id, created_at=row.created_at, area=row.area, weekday=row.weekday,
        start_min=row.start_min, end_min=row.end_min, matches=_matches(row.facts_json),
        model_text=row.model_text, model_name=row.model_name,
        problems=json.loads(row.check_problems_json), latency_ms=row.latency_ms,
        completion_tokens=row.completion_tokens, directory_pulled_at=row.directory_pulled_at,
        original_text=original_text,
    )


# --- drafts -----------------------------------------------------------------

def create_draft(
    conn: Connection,
    user_id: int,
    result: SearchResult,
    generation: Generation,
    problems: list[str],
    directory_pulled_at: datetime | None,
) -> int:
    return conn.execute(
        insert(sheet_drafts).values(
            user_id=user_id,
            created_at=utcnow(),
            area=result.area,
            weekday=result.weekday,
            start_min=result.start_min,
            end_min=result.end_min,
            facts_json=json.dumps([m.to_dict() for m in result.matches]),
            model_text=generation.text,
            model_name=generation.model,
            check_problems_json=json.dumps(problems),
            latency_ms=generation.latency_ms,
            completion_tokens=generation.completion_tokens,
            finish_reason=generation.finish_reason,
            directory_pulled_at=directory_pulled_at,
        )
    ).inserted_primary_key[0]


def get_draft(conn: Connection, user_id: int, draft_id: int) -> Draft | None:
    row = conn.execute(
        select(sheet_drafts).where(
            sheet_drafts.c.id == draft_id, sheet_drafts.c.user_id == user_id
        )
    ).first()
    return _draft(row) if row else None


def save_draft(
    conn: Connection, user_id: int, draft: Draft, text: str, problems: list[str]
) -> int:
    """Save the reviewed text as a sheet and link the draft to it."""
    sheet_id = conn.execute(
        insert(referral_sheets).values(
            user_id=user_id,
            created_at=utcnow(),
            area=draft.area,
            weekday=draft.weekday,
            start_min=draft.start_min,
            end_min=draft.end_min,
            facts_json=json.dumps([m.to_dict() for m in draft.matches]),
            model_text=text,
            model_name=draft.model_name,
            check_problems_json=json.dumps(problems),
            latency_ms=draft.latency_ms,
            completion_tokens=draft.completion_tokens,
            directory_pulled_at=draft.directory_pulled_at,
        )
    ).inserted_primary_key[0]
    conn.execute(
        update(sheet_drafts)
        .where(sheet_drafts.c.id == draft.id, sheet_drafts.c.user_id == user_id)
        .values(saved_sheet_id=sheet_id, saved_at=utcnow())
    )
    return sheet_id


def discard_draft(conn: Connection, user_id: int, draft_id: int) -> bool:
    result = conn.execute(
        delete(sheet_drafts).where(
            sheet_drafts.c.id == draft_id,
            sheet_drafts.c.user_id == user_id,
            sheet_drafts.c.saved_sheet_id.is_(None),
        )
    )
    return result.rowcount > 0


# --- saved sheets -----------------------------------------------------------

def list_sheets(conn: Connection, user_id: int) -> list[Sheet]:
    rows = conn.execute(
        select(referral_sheets)
        .where(referral_sheets.c.user_id == user_id)
        .order_by(referral_sheets.c.created_at.desc(), referral_sheets.c.id.desc())
    )
    return [_sheet(r) for r in rows]


def get_sheet(conn: Connection, user_id: int, sheet_id: int) -> Sheet | None:
    row = conn.execute(
        select(referral_sheets).where(
            referral_sheets.c.id == sheet_id, referral_sheets.c.user_id == user_id
        )
    ).first()
    if row is None:
        return None
    original = conn.execute(
        select(sheet_drafts.c.model_text).where(sheet_drafts.c.saved_sheet_id == sheet_id)
    ).scalar()
    return _sheet(row, original)


def delete_sheet(conn: Connection, user_id: int, sheet_id: int) -> bool:
    owned = conn.execute(
        select(referral_sheets.c.id).where(
            referral_sheets.c.id == sheet_id, referral_sheets.c.user_id == user_id
        )
    ).first()
    if owned is None:
        return False
    # The draft is the sheet's history; it goes with the sheet.
    conn.execute(delete(sheet_drafts).where(sheet_drafts.c.saved_sheet_id == sheet_id))
    conn.execute(delete(referral_sheets).where(referral_sheets.c.id == sheet_id))
    return True
