"""Role rules for people administration, enforced by the API.

* HR Admin and Super Admin create employee profiles (always Employee logins).
* Only a Super Admin creates Super Admins and changes roles.
* Every role gets the same organisation chart.

Runs on nucleus_alembic_scratch through the shared ``postgres_db`` fixture.
"""

import itertools
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from database import get_db
from main import app
from models.contactinfo import nc_ContactDetails
from models.emergencyContact import nc_EmergencyContact
from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday
from models.user import nc_user
from security import (
    EMPLOYEE,
    HR_ADMIN,
    ORGANIZATION_ADMIN,
    PAYROLL_ADMIN,
    RECRUITER,
    create_jwt_token,
)

_CODES = itertools.count(640000)
PASSWORD = "Welcome#2026"


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (nc_company_holiday, nc_leave_outbox, nc_notification, nc_ContactDetails, nc_EmergencyContact):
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


def _user(session, access_level: int, *, first="Test", last="User", manager=None, profile=True) -> nc_user:
    code = next(_CODES)
    user = nc_user(
        user_code=code,
        accessLevel=access_level,
        emailID=f"people-{code}@example.com",
        password="unused",
        firstName=first,
        lastName=last,
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    if profile:
        session.add(
            nc_EmployeeDetails(
                user_id=user.user_id,
                employee_code=code,
                first_name=first,
                last_name=last,
                full_name=f"{first} {last}",
                reporting_manager_user_id=None if manager is None else manager.user_id,
                is_disabled=False,
                consent_given=False,
                deleted=False,
            )
        )
        session.flush()
    return user


def _auth(user: nc_user) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(user.emailID), str(user.user_id))}"}


def _employee_body(**overrides) -> dict:
    body = {
        "email": f"new-{uuid.uuid4().hex[:10]}@example.com",
        "initial_password": PASSWORD,
        "first_name": "Riya",
        "last_name": "Sen",
        "date_of_joining": "2026-12-01",
    }
    body.update(overrides)
    return body


# --- HR Admin: create employee profile -------------------------------------


def test_hr_admin_creates_an_employee_profile(client, db):
    hr = _user(db, HR_ADMIN)
    manager = _user(db, EMPLOYEE, first="Mona", last="Manager")
    response = client.post(
        "/api/1.0/hr/employees",
        json=_employee_body(reporting_manager_user_id=str(manager.user_id)),
        headers=_auth(hr),
    )
    assert response.status_code == 201, response.text
    created = response.json()
    assert created["role"] == "Employee"
    assert created["access"] == "user"
    login = db.get(nc_user, uuid.UUID(created["member_id"]))
    assert login.accessLevel == EMPLOYEE
    assert login.created_by == hr.user_id
    assert login.password != PASSWORD  # stored hashed
    profile = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == login.user_id).one()
    assert profile.full_name == "Riya Sen"
    assert profile.reporting_manager_user_id == manager.user_id
    assert str(profile.date_of_joining) == "2026-12-01"


def test_super_admin_may_also_create_an_employee_profile(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    response = client.post("/api/1.0/hr/employees", json=_employee_body(), headers=_auth(admin))
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("level", [EMPLOYEE, RECRUITER, PAYROLL_ADMIN])
def test_other_roles_cannot_create_employee_profiles(client, db, level):
    actor = _user(db, level)
    body = _employee_body()
    response = client.post("/api/1.0/hr/employees", json=body, headers=_auth(actor))
    assert response.status_code == 403
    assert db.query(nc_user).filter(nc_user.emailID == body["email"]).first() is None


def test_hr_admin_cannot_smuggle_a_role_into_a_new_profile(client, db):
    hr = _user(db, HR_ADMIN)
    response = client.post(
        "/api/1.0/hr/employees",
        json=_employee_body(access_level=ORGANIZATION_ADMIN),
        headers=_auth(hr),
    )
    assert response.status_code == 422


def test_duplicate_email_is_refused(client, db):
    hr = _user(db, HR_ADMIN)
    existing = _user(db, EMPLOYEE)
    response = client.post(
        "/api/1.0/hr/employees",
        json=_employee_body(email=existing.emailID.upper()),
        headers=_auth(hr),
    )
    assert response.status_code == 409


def test_unknown_reporting_manager_is_refused(client, db):
    hr = _user(db, HR_ADMIN)
    response = client.post(
        "/api/1.0/hr/employees",
        json=_employee_body(reporting_manager_user_id=str(uuid.uuid4())),
        headers=_auth(hr),
    )
    assert response.status_code == 422


# --- Super Admin: create Super Admin, change roles ---------------------------


def test_super_admin_creates_another_super_admin(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    response = client.post(
        "/api/1.0/admin/super-admins",
        json={"email": "second-admin@example.com", "initial_password": PASSWORD, "first_name": "Sam", "last_name": "Root"},
        headers=_auth(admin),
    )
    assert response.status_code == 201, response.text
    assert response.json()["role"] == "Super Admin"
    created = db.get(nc_user, uuid.UUID(response.json()["member_id"]))
    assert created.accessLevel == ORGANIZATION_ADMIN


@pytest.mark.parametrize("level", [EMPLOYEE, HR_ADMIN, PAYROLL_ADMIN, RECRUITER])
def test_only_super_admin_creates_super_admins(client, db, level):
    actor = _user(db, level)
    response = client.post(
        "/api/1.0/admin/super-admins",
        json={"email": f"x-{level}@example.com", "initial_password": PASSWORD, "first_name": "X", "last_name": "Y"},
        headers=_auth(actor),
    )
    assert response.status_code == 403
    assert db.query(nc_user).filter(nc_user.emailID == f"x-{level}@example.com").first() is None


@pytest.mark.parametrize("new_level", [ORGANIZATION_ADMIN, HR_ADMIN, PAYROLL_ADMIN, RECRUITER, EMPLOYEE])
def test_super_admin_changes_any_users_role(client, db, new_level):
    admin = _user(db, ORGANIZATION_ADMIN)
    target = _user(db, EMPLOYEE if new_level != EMPLOYEE else HR_ADMIN)
    response = client.put(
        f"/api/1.0/admin/users/{target.user_id}/role",
        json={"access_level": new_level},
        headers=_auth(admin),
    )
    assert response.status_code == 200, response.text
    db.refresh(target)
    assert target.accessLevel == new_level
    assert target.updated_by == admin.user_id


@pytest.mark.parametrize("level", [EMPLOYEE, HR_ADMIN, PAYROLL_ADMIN, RECRUITER])
def test_non_super_admins_cannot_change_roles(client, db, level):
    actor = _user(db, level)
    target = _user(db, EMPLOYEE)
    response = client.put(
        f"/api/1.0/admin/users/{target.user_id}/role",
        json={"access_level": ORGANIZATION_ADMIN},
        headers=_auth(actor),
    )
    assert response.status_code == 403
    db.refresh(target)
    assert target.accessLevel == EMPLOYEE


def test_super_admin_cannot_change_own_role(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    response = client.put(
        f"/api/1.0/admin/users/{admin.user_id}/role",
        json={"access_level": EMPLOYEE},
        headers=_auth(admin),
    )
    assert response.status_code == 403
    assert "own access level" in str(response.json())
    # The endpoint rolls the request back, which also rolls back this test's
    # rows on the shared savepoint session, so the stored level is not re-read.


def test_unsupported_role_is_refused(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    target = _user(db, EMPLOYEE)
    response = client.put(
        f"/api/1.0/admin/users/{target.user_id}/role",
        json={"access_level": 99},
        headers=_auth(admin),
    )
    assert response.status_code == 422


def test_user_list_is_super_admin_only(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    hr = _user(db, HR_ADMIN)
    assert client.get("/api/1.0/admin/users", headers=_auth(hr)).status_code == 403
    response = client.get("/api/1.0/admin/users", headers=_auth(admin))
    assert response.status_code == 200
    payload = response.json()
    assert {role["label"] for role in payload["roles"]} == {
        "Super Admin", "HR Admin", "Payroll Admin", "Recruiter", "Employee",
    }
    listed = {row["member_id"] for row in payload["users"]}
    assert {str(admin.user_id), str(hr.user_id)} <= listed
    assert all("password" not in row for row in payload["users"])


# --- Workspace capabilities -----------------------------------------------


@pytest.mark.parametrize(
    "level,expected",
    [
        (EMPLOYEE, {"create_employee_profile": False, "create_super_admin": False, "manage_roles": False,
                   "remove_employee": False, "approve_removals": False}),
        (HR_ADMIN, {"create_employee_profile": True, "create_super_admin": False, "manage_roles": False,
                   "remove_employee": True, "approve_removals": False}),
        (PAYROLL_ADMIN, {"create_employee_profile": False, "create_super_admin": False, "manage_roles": False,
                        "remove_employee": False, "approve_removals": False}),
        (ORGANIZATION_ADMIN, {"create_employee_profile": True, "create_super_admin": True, "manage_roles": True,
                             "remove_employee": True, "approve_removals": True}),
    ],
)
def test_workspace_reports_capabilities(client, db, level, expected):
    user = _user(db, level)
    response = client.get("/api/1.0/me/workspace", headers=_auth(user))
    assert response.status_code == 200
    assert response.json()["capabilities"] == expected


# --- Org chart: the same for every role ------------------------------------


def test_every_role_sees_the_same_org_chart(client, db):
    boss = _user(db, ORGANIZATION_ADMIN, first="Ada", last="Boss")
    hr = _user(db, HR_ADMIN, first="Hema", last="Hr", manager=boss)
    lead = _user(db, EMPLOYEE, first="Lea", last="Lead", manager=boss)
    worker = _user(db, EMPLOYEE, first="Wes", last="Worker", manager=lead)
    payroll = _user(db, PAYROLL_ADMIN, first="Pia", last="Pay", manager=boss)

    def chart_for(viewer):
        response = client.get("/api/1.0/org/chart", headers=_auth(viewer))
        assert response.status_code == 200, response.text
        return response.json()

    def strip_viewer(node):
        return {**{k: v for k, v in node.items() if k not in {"is_viewer", "reports"}},
                "reports": [strip_viewer(r) for r in node["reports"]]}

    charts = {u.user_id: chart_for(u) for u in (boss, hr, lead, worker, payroll)}
    shapes = [[strip_viewer(root) for root in chart["roots"]] for chart in charts.values()]
    assert all(shape == shapes[0] for shape in shapes)
    assert all(chart["scope"] == "organisation" for chart in charts.values())

    def find(nodes, user_id):
        for node in nodes:
            if node["user_id"] == str(user_id):
                return node
            hit = find(node["reports"], user_id)
            if hit:
                return hit
        return None

    worker_view = charts[worker.user_id]["roots"]
    for person in (boss, hr, lead, worker, payroll):
        assert find(worker_view, person.user_id) is not None
    assert find(worker_view, worker.user_id)["is_viewer"] is True
    assert find(worker_view, boss.user_id)["is_viewer"] is False
    assert find(worker_view, lead.user_id)["role"] == "Employee"  # the assigned role, not a label
    assert find(worker_view, lead.user_id)["is_manager"] is True
    # Leave signals are present for everyone, not only managers.
    assert "on_leave_today" in find(worker_view, lead.user_id)
    assert find(worker_view, lead.user_id)["pending_approvals"] == 0
    # QA #9: about a colleague, only name, email, phone, blood group and emergency number.
    colleague = find(worker_view, lead.user_id)
    assert {"name", "email", "phone", "blood_group", "emergency_contact_number"} <= set(colleague)
    assert "date_of_joining" not in colleague


def test_org_chart_shows_a_role_change_immediately(client, db):
    admin = _user(db, ORGANIZATION_ADMIN, first="Ada", last="Boss")
    lead = _user(db, EMPLOYEE, first="Lea", last="Lead", manager=admin)
    _user(db, EMPLOYEE, first="Wes", last="Worker", manager=lead)

    def lead_node():
        roots = client.get("/api/1.0/org/chart", headers=_auth(admin)).json()["roots"]
        return roots[0]["reports"][0]

    assert lead_node()["role"] == "Employee" and lead_node()["is_manager"] is True
    assert client.put(
        f"/api/1.0/admin/users/{lead.user_id}/role", json={"access_level": HR_ADMIN}, headers=_auth(admin)
    ).status_code == 200
    assert lead_node()["role"] == "HR Admin" and lead_node()["is_manager"] is True
