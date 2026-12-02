"""QA #20: "who works under me" shows the manager's team as people, not leave history.

Runs on nucleus_alembic_scratch through the shared rolled-back ``postgres_db``.
"""

import itertools
import json
from datetime import date

import pytest
from sqlalchemy import text

import security
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.user import nc_user
from services.ai.leave.team_actions import clear_team_members, take_team_members
from services.ai.leave.tools import leave_tools
from services.leave.team_service import list_direct_reports

_CODES = itertools.count(940000)


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    from models.client import nc_client
    from models.project import nc_project

    connection = postgres_db.connection()
    for model in (nc_client, nc_project, nc_job_role):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


def _person(db, first, last, manager=None, title=None, deleted=False, left=None):
    login = nc_user(
        user_code=next(_CODES), firstName=first, lastName=last,
        emailID=f"{first.lower()}.{next(_CODES)}@example.com",
        accessLevel=security.EMPLOYEE, status=1, deleted=deleted,
    )
    db.add(login)
    db.flush()
    profile = nc_EmployeeDetails(
        employee_code=next(_CODES), user_id=login.user_id, first_name=first, last_name=last,
        full_name=f"{first} {last}", reporting_manager_user_id=manager.user_id if manager else None,
        date_of_joining=date(2025, 1, 6), last_working_date=left, deleted=False,
    )
    db.add(profile)
    db.flush()
    if title:
        db.add(nc_job_role(job_code=profile.job_code, job_role=title, status=1))
        db.flush()
    return login


def test_team_lists_active_reports_with_job_details_only(db):
    arjun = _person(db, "Arjun", "Mehta")
    _person(db, "Rohan", "Das", manager=arjun, title="Developer")
    _person(db, "Diya", "Patel", manager=arjun, title="QA Engineer")
    _person(db, "Old", "Leaver", manager=arjun, left=date(2025, 6, 30))       # left the company
    _person(db, "Gone", "Removed", manager=arjun, deleted=True)               # removed account
    _person(db, "Someone", "Else")                                            # not in the team

    team = list_direct_reports(db, manager_user_id=arjun.user_id)
    assert [m["name"] for m in team] == ["Diya Patel", "Rohan Das"]
    assert team[1]["job_title"] == "Developer"
    assert set(team[0]) == {"user_id", "name", "job_title", "work_email", "employee_code", "date_of_joining"}


def test_chat_gets_the_team_as_cards(db):
    arjun = _person(db, "Arjun", "Mehta")
    _person(db, "Rohan", "Das", manager=arjun, title="Developer")
    tools = {t.name: t for t in leave_tools({"member_id": str(arjun.user_id)}, db)}
    assert "list_my_team" in tools

    clear_team_members()
    shown = json.loads(tools["list_my_team"].invoke({}))
    assert shown["count"] == 1 and "balances" not in json.dumps(shown)
    sent = take_team_members()
    assert sent["members"][0]["name"] == "Rohan Das"

    # An employee without reports does not get the tool.
    loner = _person(db, "Kabir", "Rao")
    assert "list_my_team" not in {t.name for t in leave_tools({"member_id": str(loner.user_id)}, db)}


def test_team_balances_tool_sends_one_table(db, monkeypatch):
    # QA #26: every member comes back in the same shape, even with no balance set up.
    from decimal import Decimal
    from types import SimpleNamespace

    from services.ai.leave.team_actions import clear_team_balances, take_team_balances

    arjun = _person(db, "Arjun", "Mehta")
    _person(db, "Rohan", "Das", manager=arjun)
    balance = SimpleNamespace(
        type_code="EL", display_name="Earned Leave", entitled_quantity=Decimal("24"),
        accrued_quantity=Decimal("20"), used_quantity=Decimal("1"), reserved_quantity=Decimal("1"),
        available_quantity=Decimal("18"),
    )
    members = (
        SimpleNamespace(user_id="u-rohan", name="Rohan Das", balances=(balance,)),
        SimpleNamespace(user_id="u-isha", name="Isha Verma", balances=()),
    )
    monkeypatch.setattr("services.ai.leave.tools.list_team", lambda *a, **k: members)
    tools = {t.name: t for t in leave_tools({"member_id": str(arjun.user_id)}, db)}

    clear_team_balances()
    shown = json.loads(tools["list_team_balances"].invoke({"leave_year": 2026}))
    assert [m["name"] for m in shown["members"]] == ["Isha Verma", "Rohan Das"]
    rohan = shown["members"][1]["balances"][0]
    assert (rohan["available_quantity"], rohan["used_quantity"], rohan["pending_quantity"]) == ("18", "1", "1")
    assert take_team_balances()["leave_year"] == 2026
