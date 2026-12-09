"""Company Holiday Management on nucleus_alembic_scratch.

HR Admin adds, lists, corrects and removes company holidays through the existing
``/leaves/holidays`` routes; every active login reads the list; the assistant's
``read_holiday_calendar`` answers from the stored rows only. Years 2088-2092 are used so
no real holiday in the scratch schema interferes. Each test runs in a rolled-back transaction.
"""

import itertools
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from database import get_db
from main import app
from models.leave_policy import nc_company_holiday
from models.user import nc_user
from security import EMPLOYEE, HR_ADMIN, ORGANIZATION_ADMIN, create_jwt_token
from services.ai.org import tools as org_tools_module
from services.ai.routing_hints import (
    ALL_HOLIDAYS_HINT,
    NEXT_HOLIDAY_HINT,
    next_month_holiday_hint,
    self_service_routing_hint,
)

_CODES = itertools.count(560000)
BASE = "/api/1.0/leaves/holidays"


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    nc_company_holiday.__table__.create(postgres_db.connection(), checkfirst=True)
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _user(session, access_level: int, deleted: bool = False) -> nc_user:
    code = next(_CODES)
    user = nc_user(
        user_code=code,
        accessLevel=access_level,
        emailID=f"holiday-{code}@example.com",
        password="not-used",
        firstName="Holiday",
        lastName="Check",
        status=1,
        deleted=deleted,
    )
    session.add(user)
    session.flush()
    return user


def _auth(user: nc_user) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(user.emailID), str(user.user_id))}"}


@pytest.fixture
def hr(db):
    return _auth(_user(db, HR_ADMIN))


@pytest.fixture
def employee(db):
    return _auth(_user(db, EMPLOYEE))


def _add(client, headers, day: str, name: str):
    return client.post(BASE, json={"holiday_date": day, "holiday_name": name}, headers=headers)


def _list(client, headers, year: int):
    response = client.get(BASE, params={"year": year}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# ---- HR Admin create, list, edit, delete --------------------------------------------------


def test_hr_admin_adds_lists_in_date_order_edits_and_deletes(client, db, hr):
    later = _add(client, hr, "2091-10-02", "Founders Day")
    earlier = _add(client, hr, "2091-01-26", "  Republic Day  ")
    assert later.status_code == 200 and earlier.status_code == 200, (later.text, earlier.text)
    assert earlier.json()["holiday_name"] == "Republic Day"  # trimmed

    listed = _list(client, hr, 2091)
    assert [(h["holiday_date"], h["holiday_name"]) for h in listed] == [
        ("2091-01-26", "Republic Day"),
        ("2091-10-02", "Founders Day"),
    ]

    edited = client.post(
        f"{BASE}/{later.json()['holiday_id']}/corrections",
        json={"holiday_date": "2091-10-03", "holiday_name": "Founders' Day", "correction_reason": "Moved by circular"},
        headers=hr,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["supersedes_holiday_id"] == later.json()["holiday_id"]
    assert [h["holiday_name"] for h in _list(client, hr, 2091)] == ["Republic Day", "Founders' Day"]

    removed = client.delete(f"{BASE}/{earlier.json()['holiday_id']}", headers=hr)
    assert removed.status_code == 200, removed.text
    assert removed.json()["is_current"] is False
    assert [h["holiday_name"] for h in _list(client, hr, 2091)] == ["Founders' Day"]

    # The removed row is kept for audit, marked with who removed it and when.
    row = db.scalars(
        select(nc_company_holiday).where(nc_company_holiday.holiday_id == earlier.json()["holiday_id"])
    ).one()
    assert row.is_current is False and row.superseded_at is not None and row.superseded_by is not None

    assert client.delete(f"{BASE}/{earlier.json()['holiday_id']}", headers=hr).status_code == 409
    missing = "00000000-0000-4000-8000-000000000000"
    assert client.delete(f"{BASE}/{missing}", headers=hr).status_code == 404
    # A removed or superseded holiday cannot be edited.
    stale = client.post(
        f"{BASE}/{later.json()['holiday_id']}/corrections",
        json={"holiday_date": "2091-10-04", "holiday_name": "x", "correction_reason": "again"},
        headers=hr,
    )
    assert stale.status_code == 409


def test_empty_year_lists_nothing(client, hr, employee):
    assert _list(client, hr, 2092) == []
    assert _list(client, employee, 2092) == []


# ---- Duplicate and date validation ---------------------------------------------------------


def test_one_current_holiday_per_date(client, hr):
    first = _add(client, hr, "2090-08-15", "Independence Day")
    assert first.status_code == 200
    duplicate = _add(client, hr, "2090-08-15", "Another name")
    assert duplicate.status_code == 409
    assert "already" in duplicate.json()["message"]

    other = _add(client, hr, "2090-11-01", "Foundation Day")
    clash = client.post(
        f"{BASE}/{other.json()['holiday_id']}/corrections",
        json={"holiday_date": "2090-08-15", "holiday_name": "Foundation Day", "correction_reason": "wrong"},
        headers=hr,
    )
    assert clash.status_code == 409

    # Once removed, the date is free again.
    assert client.delete(f"{BASE}/{first.json()['holiday_id']}", headers=hr).status_code == 200
    assert _add(client, hr, "2090-08-15", "Independence Day").status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"holiday_date": "2090-02-30", "holiday_name": "Not a day"},
        {"holiday_date": "next friday", "holiday_name": "Words"},
        {"holiday_date": "1999-12-31", "holiday_name": "Too early"},
        {"holiday_date": "2101-01-01", "holiday_name": "Too late"},
        {"holiday_date": "2090-03-01", "holiday_name": "   "},
        {"holiday_date": "2090-03-01", "holiday_name": "x" * 101},
        {"holiday_date": "2090-03-01"},
        {"holiday_name": "No date"},
    ],
)
def test_invalid_dates_and_names_are_rejected(client, hr, body):
    response = client.post(BASE, json=body, headers=hr)
    assert response.status_code == 422, response.text


def test_list_year_is_validated(client, hr):
    assert client.get(BASE, params={"year": 1999}, headers=hr).status_code == 422
    assert client.get(BASE, params={"year": "twenty"}, headers=hr).status_code == 422
    assert client.get(BASE, headers=hr).status_code == 422


# ---- Authorization ---------------------------------------------------------------------------


def test_employees_read_the_list_but_cannot_change_it(client, db, hr, employee):
    added = _add(client, hr, "2089-05-01", "Labour Day")
    client.post(
        f"{BASE}/{added.json()['holiday_id']}/corrections",
        json={"holiday_date": "2089-05-02", "holiday_name": "Labour Day", "correction_reason": "Internal note"},
        headers=hr,
    )
    seen = _list(client, employee, 2089)
    assert [(h["holiday_date"], h["holiday_name"]) for h in seen] == [("2089-05-02", "Labour Day")]
    # Why HR corrected a holiday is for HR only.
    assert seen[0]["correction_reason"] is None and seen[0]["supersedes_holiday_id"] is None
    assert _list(client, hr, 2089)[0]["correction_reason"] == "Internal note"

    current_id = seen[0]["holiday_id"]
    org_admin = _auth(_user(db, ORGANIZATION_ADMIN))
    for headers in (employee, org_admin):
        assert _add(client, headers, "2089-06-01", "Sneaky Day").status_code == 403
        assert client.post(
            f"{BASE}/{current_id}/corrections",
            json={"holiday_date": "2089-06-02", "holiday_name": "x", "correction_reason": "y"},
            headers=headers,
        ).status_code == 403
        assert client.delete(f"{BASE}/{current_id}", headers=headers).status_code == 403
    assert [h["holiday_name"] for h in _list(client, hr, 2089)] == ["Labour Day"]


def test_unauthenticated_and_deleted_logins_are_rejected(client, db, hr):
    assert client.get(BASE, params={"year": 2089}).status_code in (401, 403)
    assert client.post(BASE, json={"holiday_date": "2089-07-01", "holiday_name": "x"}).status_code in (401, 403)
    gone = _auth(_user(db, HR_ADMIN, deleted=True))
    assert client.get(BASE, params={"year": 2089}, headers=gone).status_code == 401
    assert _add(client, gone, "2089-07-01", "Ghost Day").status_code == 401
    assert _list(client, hr, 2089) == []


def test_a_client_supplied_role_does_not_grant_access(client, employee):
    response = client.post(
        BASE,
        json={"holiday_date": "2089-08-01", "holiday_name": "x", "accessLevel": 5, "role": "hr_admin"},
        headers={**employee, "X-Role": "hr_admin"},
    )
    assert response.status_code == 403


# ---- Assistant -------------------------------------------------------------------------------


class _FixedDate(date):
    today_value = date(2090, 12, 20)

    @classmethod
    def today(cls):
        return cls.today_value


def _calendar(db, monkeypatch, **arguments):
    monkeypatch.setattr(org_tools_module, "date", _FixedDate)
    tool = next(t for t in org_tools_module.org_tools({"member_id": "x"}, db) if t.name == "read_holiday_calendar")
    return json.loads(tool.invoke(arguments))


def test_assistant_lists_the_stored_holidays_of_a_year(client, db, hr, monkeypatch):
    _add(client, hr, "2091-12-25", "Year End Day")
    _add(client, hr, "2091-01-26", "Republic Day")
    _add(client, hr, "2090-12-25", "Last Year Day")
    answer = _calendar(db, monkeypatch, year=2091)
    assert [(h["date"], h["name"]) for h in answer["holidays"]] == [
        ("2091-01-26", "Republic Day"),
        ("2091-12-25", "Year End Day"),
    ]
    assert "message" not in answer


def test_assistant_next_holiday_crosses_into_next_year(client, db, hr, monkeypatch):
    _add(client, hr, "2090-12-01", "Already Past")
    _add(client, hr, "2091-01-26", "Republic Day")
    answer = _calendar(db, monkeypatch, upcoming_only=True)
    assert answer["holidays"] == []  # none left in 2090
    assert "No upcoming company holidays are currently configured for 2090" in answer["message"]
    assert answer["next_holiday"] == {"date": "2091-01-26", "weekday": "Friday", "name": "Republic Day"}


def test_assistant_reads_one_month(client, db, hr, monkeypatch):
    _add(client, hr, "2091-01-26", "Republic Day")
    _add(client, hr, "2091-02-14", "February Day")
    january = _calendar(db, monkeypatch, year=2091, month=1)
    assert [h["name"] for h in january["holidays"]] == ["Republic Day"]
    assert (january["from"], january["to"]) == ("2091-01-01", "2091-01-31")
    march = _calendar(db, monkeypatch, year=2091, month=3)
    assert march["holidays"] == []
    assert "No company holidays are currently configured for March 2091" in march["message"]


def test_assistant_says_none_are_configured_for_an_empty_year(db, monkeypatch):
    answer = _calendar(db, monkeypatch, year=2088)
    assert answer["holidays"] == []
    assert answer["message"].startswith("No company holidays are currently configured for 2088.")
    assert "do not suggest or invent" in answer["message"]


def test_assistant_does_not_see_removed_holidays(client, db, hr, monkeypatch):
    added = _add(client, hr, "2091-03-03", "Cancelled Day")
    client.delete(f"{BASE}/{added.json()['holiday_id']}", headers=hr)
    answer = _calendar(db, monkeypatch, year=2091)
    assert answer["holidays"] == [] and answer["next_holiday"] is None


def test_holiday_questions_route_to_the_calendar_tool():
    assert self_service_routing_hint("What are the company holidays in 2027?") == ALL_HOLIDAYS_HINT
    assert self_service_routing_hint("Show me all company holidays.") == ALL_HOLIDAYS_HINT
    assert self_service_routing_hint("When is the next company holiday?") == NEXT_HOLIDAY_HINT
    assert self_service_routing_hint("Is there a holiday next month?").startswith(
        "Routing: this asks about company holidays next month."
    )
    assert "year=2027 and month=1" in next_month_holiday_hint(date(2026, 12, 10))
    assert "year=2027 and month=6" in next_month_holiday_hint(date(2027, 5, 31))
    for hint in (ALL_HOLIDAYS_HINT, NEXT_HOLIDAY_HINT, next_month_holiday_hint()):
        assert "currently configured" in hint
