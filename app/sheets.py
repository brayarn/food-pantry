"""Saved referral sheets.

Every read and delete is filtered by the signed-in user's ID, which comes from
the session, so one account can never see or change another's sheets.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Connection

from app.db import referral_sheets, utcnow
from app.llm import Generation
from app.search import WEEKDAYS, Match, SearchResult, fmt_time


@dataclass
class Sheet:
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

    @property
    def window(self) -> str:
        return f"{WEEKDAYS[self.weekday]} {fmt_time(self.start_min)} to {fmt_time(self.end_min)}"


def _sheet(row) -> Sheet:
    return Sheet(
        id=row.id,
        created_at=row.created_at,
        area=row.area,
        weekday=row.weekday,
        start_min=row.start_min,
        end_min=row.end_min,
        matches=[Match.from_dict(m) for m in json.loads(row.facts_json)],
        model_text=row.model_text,
        model_name=row.model_name,
        problems=json.loads(row.check_problems_json),
        latency_ms=row.latency_ms,
        completion_tokens=row.completion_tokens,
        directory_pulled_at=row.directory_pulled_at,
    )


def create_sheet(
    conn: Connection,
    user_id: int,
    result: SearchResult,
    generation: Generation,
    problems: list[str],
    directory_pulled_at: datetime | None,
) -> int:
    return conn.execute(
        insert(referral_sheets).values(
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
            directory_pulled_at=directory_pulled_at,
        )
    ).inserted_primary_key[0]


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
    return _sheet(row) if row else None


def delete_sheet(conn: Connection, user_id: int, sheet_id: int) -> bool:
    result = conn.execute(
        delete(referral_sheets).where(
            referral_sheets.c.id == sheet_id, referral_sheets.c.user_id == user_id
        )
    )
    return result.rowcount > 0
