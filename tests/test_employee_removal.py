"""QA #21: HR Admin removes an employee; a Super Admin approves.

Runs on nucleus_alembic_scratch through the shared rolled-back ``postgres_db``.
"""

import itertools
from datetime import date

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

import security
from database import get_db
from main import app
from models.employee_removal import nc_employee_removal_request
from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from security import create_jwt_token
from services import people_removal
from services.ai.hr.tools import hr_tools
from services.workspace import capabilities_for

_CODES = itertools.count(910000)


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    from models.contactinfo import nc_ContactDetails
    from models.jobDetails import nc_job_role
    from models.client import nc_client
    from models.project import nc_project

    connection = postgres_db.connection()
    for model in (nc_employee_removal_request, nc_client, nc_project, nc_job_role, nc_ContactDetails):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _login(db, access, first="Priya", last="Sharma"):
    row = nc_user(
        user_code=next(_CODES), firstName=first, lastName=last,
        emailID=f"{first.lower()}.{next(_CODES)}@example.com",
        accessLevel=access, status=1, deleted=False,
    )
    db.add(row)
    db.flush()
    return row


def _employee(db, first="Kabir", last="Rao", manager=None):
    login = _login(db, security.EMPLOYEE, first, last)
    profile = nc_EmployeeDetails(
        employee_code=next(_CODES), user_id=login.user_id, first_name=first, last_name=last,
        full_name=f"{first} {last}", reporting_manager_user_id=manager.user_id if manager else None,
        deleted=False,
    )
    db.add(profile)
    db.flush()
    return login, profile


def _who(user):
    return {"member_id": str(user.user_id)}


def _auth(user):
    return {"Authorization": f"Bearer {create_jwt_token(str(user.emailID), str(user.user_id))}"}


def test_hr_requests_and_super_admin_approves_over_rest(db, client):
    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    kabir, profile = _employee(db)

    raised = client.post(
        f"/api/1.0/hr/employees/{kabir.user_id}/removal-requests",
        json={"reason": "Resigned", "last_working_date": "2026-12-31"}, headers=_auth(hr),
    )
    assert raised.status_code == 201, raised.text
    request = raised.json()
    assert request["status"] == "pending" and request["target_name"] == "Kabir Rao"
    db.refresh(kabir)
    assert kabir.status == 1 and kabir.deleted is False  # nothing changes until approval

    # HR cannot approve; the Super Admin sees it in the queue and approves.
    denied = client.post(f"/api/1.0/admin/removal-requests/{request['request_id']}/approve", json={}, headers=_auth(hr))
    assert denied.status_code == 403
    queue = client.get("/api/1.0/hr/removal-requests", headers=_auth(boss)).json()["requests"]
    assert [r["request_id"] for r in queue] == [request["request_id"]]
    approved = client.post(
        f"/api/1.0/admin/removal-requests/{request['request_id']}/approve",
        json={"note": "OK"}, headers=_auth(boss),
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    db.refresh(kabir)
    db.refresh(profile)
    assert kabir.status == 0 and kabir.deleted is True
    assert profile.deleted is True and profile.last_working_date == date(2026, 12, 31)


def test_super_admin_can_reject(db):
    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    kabir, _ = _employee(db)
    view = people_removal.request_removal(db, current_user=_who(hr), target_user_id=kabir.user_id, reason="Test")
    rejected = people_removal.reject_removal(db, current_user=_who(boss), request_id=view["request_id"], note="Keep")
    assert rejected["status"] == "rejected" and rejected["decision_note"] == "Keep"
    db.refresh(kabir)
    assert kabir.status == 1 and kabir.deleted is False
    with pytest.raises(HTTPException) as again:
        people_removal.approve_removal(db, current_user=_who(boss), request_id=view["request_id"])
    assert again.value.status_code == 409


def test_super_admin_request_applies_at_once(db):
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    kabir, _ = _employee(db)
    view = people_removal.request_removal(db, current_user=_who(boss), target_user_id=kabir.user_id, reason="Left")
    assert view["status"] == "approved"
    db.refresh(kabir)
    assert kabir.deleted is True


def test_safeguards(db):
    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    manager, _ = _employee(db, "Arjun", "Mehta")
    _employee(db, "Diya", "Patel", manager=manager)
    kabir, _ = _employee(db)
    worker = _login(db, security.EMPLOYEE, "Sneha", "Kapoor")

    def refused(actor, target, status):
        with pytest.raises(HTTPException) as err:
            people_removal.request_removal(db, current_user=_who(actor), target_user_id=target.user_id, reason="x")
        assert err.value.status_code == status, err.value.detail
        return err.value.detail

    refused(hr, hr, 409)                                 # not yourself
    refused(hr, boss, 409)                               # not a Super Admin
    assert "direct report" in refused(hr, manager, 409)  # reassign reports first
    refused(worker, kabir, 403)                          # employees cannot request
    people_removal.request_removal(db, current_user=_who(hr), target_user_id=kabir.user_id, reason="x")
    assert "already waiting" in refused(hr, kabir, 409)  # one open request per person


def test_hr_sees_only_their_own_requests(db):
    hr1 = _login(db, security.HR_ADMIN)
    hr2 = _login(db, security.HR_ADMIN, "Isha", "Verma")
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    a, _ = _employee(db, "Aarav", "Sharma")
    b, _ = _employee(db, "Rohan", "Das")
    people_removal.request_removal(db, current_user=_who(hr1), target_user_id=a.user_id, reason="x")
    people_removal.request_removal(db, current_user=_who(hr2), target_user_id=b.user_id, reason="y")
    names = lambda u: {r["target_name"] for r in people_removal.list_removal_requests(db, current_user=_who(u))}
    assert names(hr1) == {"Aarav Sharma"}
    assert names(boss) >= {"Aarav Sharma", "Rohan Das"}


def test_chat_tools_and_capabilities_by_role(db):
    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    hr_names = {t.name for t in hr_tools(_who(hr), db)}
    boss_names = {t.name for t in hr_tools(_who(boss), db)}
    assert {"propose_employee_removal", "list_removal_requests"} <= hr_names
    assert not {"propose_approve_removal", "propose_reject_removal"} & hr_names
    assert {"propose_employee_removal", "propose_approve_removal", "propose_reject_removal"} <= boss_names
    assert capabilities_for(security.HR_ADMIN)["remove_employee"] is True
    assert capabilities_for(security.HR_ADMIN)["approve_removals"] is False
    assert capabilities_for(security.ORGANIZATION_ADMIN)["approve_removals"] is True
    assert capabilities_for(security.EMPLOYEE)["remove_employee"] is False


def test_chat_shows_the_real_refusal_reason_and_requester_name(db):
    import json

    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    manager, _ = _employee(db, "Arjun", "Mehta")
    _employee(db, "Diya", "Patel", manager=manager)
    tools = {t.name: t for t in hr_tools(_who(hr), db)}
    refused = json.loads(tools["propose_employee_removal"].invoke(
        {"user_id": str(manager.user_id), "employee_name": "Arjun Mehta", "reason": "x"}))
    assert "direct report" in refused["error"] and "Diya Patel" in refused["error"]

    kabir, _ = _employee(db)
    people_removal.request_removal(db, current_user=_who(hr), target_user_id=kabir.user_id, reason="Resigned")
    listed = people_removal.list_removal_requests(db, current_user=_who(boss))
    assert listed[0]["requested_by_name"] == "Priya Sharma"


def test_removal_card_names_the_person_from_the_database(db, monkeypatch):
    """H-10: the Confirm card shows the database record; a name that doesn't match the id is refused."""
    import json

    import services.ai.hr.tools as hr_module

    hr = _login(db, security.HR_ADMIN)
    kabir, profile = _employee(db)
    captured = {}
    monkeypatch.setattr(hr_module, "propose_confirmation", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(hr_module, "require_conversation_id", lambda: __import__("uuid").uuid4())
    tools = {t.name: t for t in hr_tools(_who(hr), db)}

    wrong = json.loads(tools["propose_employee_removal"].invoke(
        {"user_id": str(kabir.user_id), "employee_name": "Rahul Mehta", "reason": "Resigned"}))
    assert wrong["refused"] is True and "Kabir Rao" in wrong["error"] and not captured

    card = json.loads(tools["propose_employee_removal"].invoke(
        {"user_id": str(kabir.user_id), "employee_name": "kabir", "reason": "Resigned"}))
    assert card["preview"]["employee_name"] == "Kabir Rao"
    assert card["preview"]["employee_code"] == profile.employee_code
    assert captured["arguments"]["target_user_id"] == str(kabir.user_id)
    db.refresh(kabir)
    assert kabir.status == 1 and kabir.deleted is False  # a card changes nothing
