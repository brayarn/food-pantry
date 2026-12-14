from datetime import date

import pytest

from app.search import SearchError, fmt_time, is_weekly, search, upcoming_dates, validate_query
from tests.helpers import browser, load_sample, login

TUESDAY = date(2026, 12, 8)
SATURDAY = 5


@pytest.mark.parametrize(
    "frequency, expected",
    [
        ("1st of the Month", ["2027-01-02", "2027-02-06"]),
        ("2nd and 4th of the Month", ["2026-12-12", "2026-12-26"]),
        ("Last of the Month", ["2026-12-26", "2027-01-30"]),
        ("Every Week", ["2026-12-12", "2026-12-19"]),
        (None, ["2026-12-12", "2026-12-19"]),
        ("Every Other Week", []),  # the source does not say which weeks
        ("Monthly", []),
    ],
)
def test_upcoming_dates(frequency, expected):
    got = [d.isoformat() for d in upcoming_dates(frequency, SATURDAY, TUESDAY)]
    assert got == expected


def test_fmt_time():
    assert [fmt_time(m) for m in (0, 540, 720, 1065)] == ["12:00 AM", "9:00 AM", "12:00 PM", "5:45 PM"]


@pytest.mark.parametrize(
    "area, day, start, end",
    [
        ("2074", "5", "09:00", "12:00"),
        ("<script>", "5", "09:00", "12:00"),
        ("20747", "9", "09:00", "12:00"),
        ("20747", "5", "12:00", "09:00"),
        ("20747", "5", "9am", "12:00"),
    ],
)
def test_bad_queries_are_rejected(area, day, start, end):
    with pytest.raises(SearchError):
        validate_query(area, day, start, end)


def run(conn, area, weekday, start, end):
    return search(conn, area, weekday, start, end, radius_miles=3.0, today=TUESDAY)


def test_saturday_morning_near_a_zip(conn):
    load_sample(conn)
    result = run(conn, "20747", SATURDAY, 9 * 60, 12 * 60)
    assert result.center_found
    # Alpha (same ZIP) then Bravo (2.2 mi). Charlie is 17 mi away and
    # Delta opens at 1 PM, outside the window.
    assert [m.name for m in result.matches] == ["Test Pantry Alpha", "Test Pantry Bravo"]
    alpha, bravo = result.matches
    assert alpha.distance_miles < bravo.distance_miles <= 3.0
    assert bravo.slots[0].appointment_only is True
    assert bravo.slots[0].upcoming == ["2026-12-12", "2026-12-26"]


def test_window_edges_do_not_count_as_open(conn):
    load_sample(conn)
    # Alpha closes at 11:00, so an 11:00-11:30 window misses it.
    result = run(conn, "20747", SATURDAY, 11 * 60, 11 * 60 + 30)
    assert [m.name for m in result.matches] == ["Test Pantry Bravo"]


def test_other_days_use_their_own_hours(conn):
    load_sample(conn)
    result = run(conn, "20747", 1, 17 * 60, 19 * 60)  # Tuesday evening
    assert [m.name for m in result.matches] == ["Test Pantry Alpha"]


def test_city_names_work_like_zips(conn):
    load_sample(conn)
    result = run(conn, "district heights", SATURDAY, 9 * 60, 12 * 60)
    assert [m.name for m in result.matches] == ["Test Pantry Alpha", "Test Pantry Bravo"]


def test_unknown_area_finds_nothing(conn):
    load_sample(conn)
    result = run(conn, "20001", SATURDAY, 9 * 60, 12 * 60)
    assert not result.center_found
    assert result.matches == []


def test_search_page_lists_matches(app):
    with app.state.engine.begin() as conn:
        load_sample(conn)
    client = browser(app)
    login(client, "alice", "alice password")
    page = client.get("/search", params={"area": "20747", "day": "5", "start": "09:00", "end": "12:00"})
    assert page.status_code == 200
    assert "Test Pantry Alpha" in page.text
    assert "Test Pantry Delta" not in page.text
    assert "Appointment required." in page.text


def test_search_page_explains_bad_input(app):
    client = browser(app)
    login(client, "alice", "alice password")
    page = client.get("/search", params={"area": "x", "day": "5", "start": "09:00", "end": "12:00"})
    assert page.status_code == 400
    assert "5-digit ZIP code" in page.text


def test_search_requires_sign_in(app):
    response = browser(app).get("/search", params={"area": "20747", "day": "5", "start": "09:00", "end": "12:00"})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize(
    "frequency, weekly",
    [(None, True), ("Every Week", True), ("Weekly", True), ("Every Other Week", False),
     ("Bi-weekly", False), ("Biweekly", False), ("1st of the Month", False)],
)
def test_is_weekly(frequency, weekly):
    assert is_weekly(frequency) is weekly


def test_directions_and_phone_links_come_from_the_directory(conn):
    load_sample(conn)
    bravo = run(conn, "20747", SATURDAY, 9 * 60, 12 * 60).matches[1]
    assert bravo.directions_url == (
        "https://www.google.com/maps/dir/?api=1&destination="
        "200+Sample+St%2C+Capitol+Heights%2C+MD+20743"
    )
    assert bravo.phone_url == "tel:+15550100202"


def test_search_page_links_directions(app):
    with app.state.engine.begin() as conn:
        load_sample(conn)
    client = browser(app)
    login(client, "alice", "alice password")
    page = client.get("/search", params={"area": "20747", "day": "5", "start": "09:00", "end": "12:00"})
    assert "https://www.google.com/maps/dir/?api=1&amp;destination=100+Example+Ave" in page.text
    assert 'href="tel:+15550100101"' in page.text
