"""Load the pantry directory from the Capital Area Food Bank's Get Help map.

The food bank publishes the data behind its public "Get Help" map as an ArcGIS
feature layer. Each record is one partner pantry with an address, phone, and
for each weekday up to three distribution slots (start, end, frequency,
requirements). This module turns those records into `pantries` and
`pantry_hours` rows. The data is pulled live at deploy time rather than kept in
the repository, and every page shows when it was pulled.
"""

import json
import re
import urllib.parse
import urllib.request
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Connection

from app.db import directory_imports, pantries, pantry_hours

DEFAULT_SOURCE = (
    "https://services.arcgis.com/oCjyzxNy34f0pJCV/arcgis/rest/services/"
    "Get_Help_Map_Source_Data/FeatureServer/0/query"
)
ATTRIBUTION = "Capital Area Food Bank, Get Help map partner data"

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
SLOTS_PER_DAY = 3

# Values the source uses to mean "nothing here".
_EMPTY = {"", "0", "none", "null", "n/a", "na", "false"}
_TIME_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([AaPp])\.?\s*[Mm]?\.?\s*$")


def clean(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text.lower() in _EMPTY else text


def is_true(value) -> bool:
    return str(value or "").strip().lower() in {"true", "yes", "1", "y"}


def parse_time(value) -> int | None:
    """'9:00 AM' -> 540 (minutes after midnight); None if it cannot be read."""
    text = clean(value)
    if text is None:
        return None
    m = _TIME_RE.match(text)
    if m:
        hour, minute, half = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower()
        if not (1 <= hour <= 12 and 0 <= minute < 60):
            return None
        hour = hour % 12 + (12 if half == "p" else 0)
        return hour * 60 + minute
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text)  # 24-hour fallback
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def _zip5(value) -> str | None:
    text = clean(value)
    if text is None:
        return None
    m = re.match(r"\d{5}", text)
    return m.group(0) if m else None


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_record(attrs: dict) -> tuple[dict, list[dict]] | None:
    """One source record -> (pantry row, slot rows), or None if unusable."""
    ref, name = clean(attrs.get("agency_ref")), clean(attrs.get("name"))
    address = ", ".join(
        part for part in (clean(attrs.get("address1")), clean(attrs.get("address2"))) if part
    )
    if not ref or not name or not address:
        return None
    pantry = {
        "agency_ref": ref,
        "name": name,
        "address": address,
        "city": clean(attrs.get("city")),
        "state": clean(attrs.get("state")),
        "county": clean(attrs.get("county_name")),
        "zip": _zip5(attrs.get("zip")),
        "phone": clean(attrs.get("phone")),
        "latitude": _float(attrs.get("latitude")),
        "longitude": _float(attrs.get("longitude")),
    }
    slots: list[dict] = []
    seen: dict[tuple, list[int]] = {}
    for weekday, day in enumerate(DAYS):
        for i in range(1, SLOTS_PER_DAY + 1):
            start = parse_time(attrs.get(f"{day}_start{i}"))
            end = parse_time(attrs.get(f"{day}_end{i}"))
            if start is None or end is None or end <= start:
                continue
            frequency = clean(attrs.get(f"{day}_Frequency{i}"))
            # The source often repeats slot 1 in slots 2 and 3, sometimes with
            # the frequency left blank. Same day and hours with the same or a
            # blank frequency is one slot; keep whichever copy has a frequency.
            same_hours = seen.get((weekday, start, end), [])
            if frequency is None and same_hours:
                continue
            if any(slots[j]["frequency"] in (frequency, None) for j in same_hours):
                j = next(j for j in same_hours if slots[j]["frequency"] in (frequency, None))
                slots[j]["frequency"] = frequency
                continue
            seen.setdefault((weekday, start, end), []).append(len(slots))
            residents = attrs.get(f"{day}_ResidentsOnly{i}")
            slots.append(
                {
                    "weekday": weekday,
                    "start_min": start,
                    "end_min": end,
                    "frequency": frequency,
                    "appointment_only": is_true(attrs.get(f"{day}_ApptOnly{i}")),
                    "residents_only": "Yes" if is_true(residents) else clean(residents),
                    "requirements": clean(attrs.get(f"{day}_Reqs{i}")),
                    "notes": clean(attrs.get(f"{day}_Notes{i}")),
                    "food_format": clean(attrs.get(f"{day}_FoodFormat{i}")),
                    "service_model": clean(attrs.get(f"{day}_Dmodel{i}")),
                }
            )
    return pantry, slots


def features_from_pages(pages: Iterable[dict]) -> list[dict]:
    """Attribute dicts from one or more ArcGIS query responses."""
    records = []
    for page in pages:
        if "error" in page:
            raise RuntimeError(f"ArcGIS returned an error: {page['error']}")
        records.extend(f.get("attributes", {}) for f in page.get("features", []))
    return records


def fetch_pages(source: str = DEFAULT_SOURCE, page_size: int = 1000, timeout: int = 60):
    """Yield every page of the layer, following ArcGIS's paging."""
    offset = 0
    while True:
        params = urllib.parse.urlencode(
            {
                "where": "1=1",
                "outFields": "*",
                "returnGeometry": "false",
                "orderByFields": "FID",
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "json",
            }
        )
        request = urllib.request.Request(
            f"{source}?{params}", headers={"User-Agent": "pantry-referral-class-project"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            page = json.load(response)
        yield page
        count = len(page.get("features", []))
        if not page.get("exceededTransferLimit") or count == 0:
            return
        offset += count


def load_directory(
    conn: Connection, records: list[dict], source: str, pulled_at: datetime
) -> tuple[int, int]:
    """Replace the directory with these records. Returns (pantries, slots) loaded."""
    parsed: dict[str, tuple[dict, list[dict]]] = {}
    for attrs in records:
        result = parse_record(attrs)
        if result is None:
            continue
        pantry, slots = result
        if pantry["agency_ref"] in parsed:  # same partner listed twice: keep all slots
            parsed[pantry["agency_ref"]][1].extend(slots)
        else:
            parsed[pantry["agency_ref"]] = (pantry, slots)

    conn.execute(delete(pantry_hours))
    conn.execute(delete(pantries))
    slot_count = 0
    for pantry, slots in parsed.values():
        pantry_id = conn.execute(insert(pantries).values(**pantry)).inserted_primary_key[0]
        if slots:
            conn.execute(insert(pantry_hours), [{"pantry_id": pantry_id, **s} for s in slots])
            slot_count += len(slots)
    conn.execute(
        insert(directory_imports).values(
            source=source,
            pulled_at=pulled_at,
            pantry_count=len(parsed),
            slot_count=slot_count,
        )
    )
    return len(parsed), slot_count


def latest_import(conn: Connection):
    return conn.execute(
        select(directory_imports).order_by(directory_imports.c.pulled_at.desc()).limit(1)
    ).first()
