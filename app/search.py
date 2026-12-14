"""Find pantries near an area that are open during a client's pickup window.

All of the matching is done here, in plain code against the database: which
pantries are near, which are open on that day and time, and which upcoming
dates a monthly schedule falls on. The model is only asked to write these
facts up in plain language afterward.
"""

import math
import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from urllib.parse import quote_plus

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from app.db import pantries, pantry_hours

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
ZIP_RE = re.compile(r"^\d{5}$")
PLACE_RE = re.compile(r"^[A-Za-z][A-Za-z .'-]{1,59}$")
MAX_RESULTS = 5


class SearchError(ValueError):
    """Input the search cannot use, with a message for the volunteer."""


def fmt_time(minutes: int) -> str:
    """540 -> '9:00 AM'."""
    hour, minute = divmod(minutes, 60)
    half = "AM" if hour < 12 else "PM"
    return f"{hour % 12 or 12}:{minute:02d} {half}"


def parse_clock(value: str) -> int:
    """'09:30' from an <input type=time> -> 570."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise SearchError("Times must look like 09:30.")
    return int(m.group(1)) * 60 + int(m.group(2))


def miles_between(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance in miles."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(a))


_ORDINALS = {"1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3,
             "4th": 4, "fourth": 4, "5th": 5, "fifth": 5, "last": -1}


def is_weekly(frequency: str | None) -> bool:
    """True if a slot runs every week (no frequency listed counts as weekly)."""
    text = (frequency or "every week").lower()
    if "other" in text or "bi-weekly" in text or "biweekly" in text:
        return False
    return "every week" in text or "weekly" in text


def upcoming_dates(frequency: str | None, weekday: int, today: date, count: int = 2) -> list[date]:
    """Next dates a slot runs, or [] when the schedule cannot be worked out.

    Understands weekly schedules and "Nth (and Mth) of the month" schedules.
    "Every other week" is left as [] because the source does not say which weeks.
    """
    text = (frequency or "every week").lower()
    if "other" in text or "bi-weekly" in text or "biweekly" in text:
        return []
    weekly = is_weekly(frequency)
    ordinals = {n for word, n in _ORDINALS.items() if re.search(rf"\b{word}\b", text)}
    if not weekly and not ordinals:
        return []

    found = []
    day = today + timedelta(days=(weekday - today.weekday()) % 7)
    while len(found) < count and day <= today + timedelta(days=120):
        nth = (day.day - 1) // 7 + 1
        is_last = (day + timedelta(days=7)).month != day.month
        if weekly or nth in ordinals or (is_last and -1 in ordinals):
            found.append(day)
        day += timedelta(days=7)
    return found


# Client needs the directory can actually answer. Each reads one structured
# field of a slot and says True (fits), False (does not), or None (the field is
# blank, so the directory does not say). Dietary, cultural, and allergy needs
# are left out on purpose: the data has no such fields (1 of 610 slots mentions
# halal, none kosher), and a guess about allergens could hurt someone.
NEEDS = {
    "delivery": ("Home delivery", "Home delivery (client can't travel)"),
    "walk_up": ("Walk-up", "Walk-up (client has no car)"),
    "prepared": ("Prepared meals", "Prepared meals (no kitchen to cook in)"),
    "no_appointment": ("No appointment", "No appointment needed"),
}


def _lists(text: str | None, phrase: str) -> bool | None:
    if not text or text.strip().lower() in {"", "other"}:
        return None
    return phrase in text.lower()


def slot_fits(need: str, slot: "Slot") -> bool | None:
    if need == "delivery":
        return _lists(slot.service_model, "home delivery")
    if need == "walk_up":
        return _lists(slot.service_model, "walk up")
    if need == "prepared":
        return _lists(slot.food_format, "prepared meals")
    if need == "no_appointment":
        return not slot.appointment_only
    raise ValueError(f"unknown need: {need}")


def clean_needs(values) -> tuple[str, ...]:
    """Known needs from form or query values, in a fixed order, ignoring the rest."""
    chosen = set(values or ())
    return tuple(n for n in NEEDS if n in chosen)


@dataclass
class Slot:
    weekday: int
    start_min: int
    end_min: int
    frequency: str | None
    appointment_only: bool
    residents_only: str | None
    requirements: str | None
    notes: str | None
    food_format: str | None
    service_model: str | None
    upcoming: list[str] = field(default_factory=list)  # ISO dates

    @property
    def when(self) -> str:
        text = f"{WEEKDAYS[self.weekday]} {fmt_time(self.start_min)} to {fmt_time(self.end_min)}"
        return f"{text} ({self.frequency})" if self.frequency else text


@dataclass
class Match:
    agency_ref: str
    name: str
    address: str
    city: str | None
    state: str | None
    zip: str | None
    phone: str | None
    distance_miles: float | None
    slots: list[Slot]
    # For a "may fit" pantry: the needs the directory leaves blank.
    unknown_needs: list[str] = field(default_factory=list)

    @property
    def full_address(self) -> str:
        place = ", ".join(p for p in (self.city, self.state) if p)
        tail = " ".join(p for p in (place, self.zip) if p)
        return f"{self.address}, {tail}" if tail else self.address

    @property
    def directions_url(self) -> str:
        """Google Maps directions to the directory's address (never the model's)."""
        return "https://www.google.com/maps/dir/?api=1&destination=" + quote_plus(self.full_address)

    @property
    def phone_url(self) -> str | None:
        """A tel: link so the number can be tapped on a phone."""
        digits = re.sub(r"\D", "", self.phone or "")
        return f"tel:+1{digits[-10:]}" if len(digits) >= 10 else None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Match":
        slots = [Slot(**s) for s in data["slots"]]
        return cls(**{**data, "slots": slots})


@dataclass
class SearchResult:
    area: str
    weekday: int
    start_min: int
    end_min: int
    center_found: bool
    matches: list[Match]
    needs: tuple[str, ...] = ()
    # Pantries open in the window whose directory entry leaves a needed field
    # blank: they may fit, but the volunteer should call to check.
    maybe: list[Match] = field(default_factory=list)
    # Pantries open in the window that the directory says do not fit the needs.
    excluded: int = 0

    @property
    def need_labels(self) -> list[str]:
        return [NEEDS[n][1] for n in self.needs]

    @property
    def window(self) -> str:
        return f"{WEEKDAYS[self.weekday]} {fmt_time(self.start_min)} to {fmt_time(self.end_min)}"


def validate_query(area: str, weekday, start: str, end: str) -> tuple[str, int, int, int]:
    area = (area or "").strip()
    if not (ZIP_RE.fullmatch(area) or PLACE_RE.fullmatch(area)):
        raise SearchError("Enter a 5-digit ZIP code or a city name, such as 20747 or Laurel.")
    try:
        day = int(weekday)
    except (TypeError, ValueError):
        raise SearchError("Pick a day of the week.") from None
    if not 0 <= day <= 6:
        raise SearchError("Pick a day of the week.")
    start_min, end_min = parse_clock(start), parse_clock(end)
    if end_min <= start_min:
        raise SearchError("The pickup window must end after it starts.")
    return area, day, start_min, end_min


def _center(conn: Connection, area: str) -> tuple[float, float] | None:
    """The middle of the listed pantries in that ZIP or city."""
    where = (
        pantries.c.zip == area
        if ZIP_RE.fullmatch(area)
        else func.lower(pantries.c.city) == area.lower()
    )
    row = conn.execute(
        select(func.avg(pantries.c.latitude), func.avg(pantries.c.longitude)).where(
            where, pantries.c.latitude.is_not(None), pantries.c.longitude.is_not(None)
        )
    ).one()
    return (row[0], row[1]) if row[0] is not None else None


def search(
    conn: Connection,
    area: str,
    weekday: int,
    start_min: int,
    end_min: int,
    radius_miles: float,
    today: date,
    needs: tuple[str, ...] = (),
) -> SearchResult:
    center = _center(conn, area)
    rows = conn.execute(
        select(pantries, pantry_hours)
        .join(pantry_hours, pantry_hours.c.pantry_id == pantries.c.id)
        .where(
            pantry_hours.c.weekday == weekday,
            # open at some point inside the window
            pantry_hours.c.start_min < end_min,
            pantry_hours.c.end_min > start_min,
        )
        .order_by(pantries.c.id, pantry_hours.c.start_min)
    ).all()

    by_ref: dict[str, Match] = {}
    for r in rows:
        in_area = r.zip == area if ZIP_RE.fullmatch(area) else (r.city or "").lower() == area.lower()
        distance = None
        if center and r.latitude is not None and r.longitude is not None:
            distance = round(miles_between(center[0], center[1], r.latitude, r.longitude), 1)
        if not in_area and (distance is None or distance > radius_miles):
            continue
        match = by_ref.get(r.agency_ref)
        if match is None:
            match = by_ref[r.agency_ref] = Match(
                agency_ref=r.agency_ref, name=r.name, address=r.address, city=r.city,
                state=r.state, zip=r.zip, phone=r.phone, distance_miles=distance, slots=[],
            )
        match.slots.append(
            Slot(
                weekday=r.weekday, start_min=r.start_min, end_min=r.end_min,
                frequency=r.frequency, appointment_only=r.appointment_only,
                residents_only=r.residents_only, requirements=r.requirements, notes=r.notes,
                food_format=r.food_format, service_model=r.service_model,
                upcoming=[d.isoformat() for d in upcoming_dates(r.frequency, r.weekday, today)],
            )
        )

    ordered = sorted(
        by_ref.values(),
        key=lambda m: (m.distance_miles is None, m.distance_miles or 0, m.name),
    )
    fits, maybe, excluded = _apply_needs(ordered, needs)
    return SearchResult(
        area=area, weekday=weekday, start_min=start_min, end_min=end_min,
        center_found=center is not None, matches=fits[:MAX_RESULTS],
        needs=needs, maybe=maybe[:MAX_RESULTS], excluded=excluded,
    )


def _apply_needs(matches: list[Match], needs: tuple[str, ...]):
    """Split pantries into those that fit every need, may fit, or do not.

    A pantry fits if one of its open slots meets every need. It may fit if no
    slot is ruled out but the directory leaves a needed field blank. Only the
    slots that fit (or may fit) are kept, so the note describes those.
    """
    if not needs:
        return matches, [], 0
    fits, maybe, excluded = [], [], 0
    for m in matches:
        verdicts = [(s, [slot_fits(n, s) for n in needs]) for s in m.slots]
        good = [s for s, v in verdicts if all(x is True for x in v)]
        unsure = [s for s, v in verdicts if None in v and False not in v]
        if good:
            m.slots = good
            fits.append(m)
        elif unsure:
            m.slots = unsure
            m.unknown_needs = [
                n for n in needs if all(slot_fits(n, s) is None for s in unsure)
            ]
            maybe.append(m)
        else:
            excluded += 1
    return fits, maybe, excluded
