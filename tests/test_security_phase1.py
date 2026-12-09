"""Production readiness audit, phase 1 security fixes (9 Dec 2026).

C-02  Direct employee-profile deletion is refused for every role; removal goes
      through the HR request + Super Admin approval workflow only.
C-03  Job-role routes check the role first, never trust job_code blindly, and
      keep the existing status rules.
H-01  Unexpected exceptions are logged with a traceback and never returned to
      the client; intentional validation messages still are.

Runs on nucleus_alembic_scratch through the shared rolled-back ``postgres_db``.
"""

import itertools
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import security
from database import get_db
from main import app
from models.client import nc_client
from models.employee_removal import nc_employee_removal_request
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.project import nc_project
from models.user import nc_user
from security import create_jwt_token

_CODES = itertools.count(930000)
ROOT = Path(__file__).resolve().parents[1]
SECRET = "SELECT aadhaar_number FROM nc_identification -- C:\\srv\\nucleus\\.env password=hunter2"


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    from models.contactinfo import nc_ContactDetails

    connection = postgres_db.connection()
    for model in (nc_employee_removal_request, nc_client, nc_project, nc_job_role, nc_ContactDetails):
        model.__table__.create(connection, checkfirst=True)
    # Commit = release this test's savepoint, so a refused request's rollback keeps the
    # rows set up here; the outer transaction is still rolled back after the test.
    postgres_db.commit()
    return postgres_db


@pytest.fixture(autouse=True)
def _loggers_enabled(monkeypatch):
    # Migration tests run Alembic in-process; its fileConfig() disables every logger that
    # already exists, which would hide the error logs these tests assert on.
    for name in ("nucleus.api", "services.personal_info"):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _login(db, access, first="Priya", last="Sharma"):
    code = next(_CODES)
    row = nc_user(user_code=code, firstName=first, lastName=last, emailID=f"{first.lower()}.{code}@example.com",
                  accessLevel=access, status=1, deleted=False)
    db.add(row)
    db.flush()
    return row


def _employee(db, first="Kabir", last="Rao", access=security.EMPLOYEE, manager=None):
    login = _login(db, access, first, last)
    profile = nc_EmployeeDetails(
        employee_code=next(_CODES), user_id=login.user_id, first_name=first, last_name=last,
        full_name=f"{first} {last}", reporting_manager_user_id=manager.user_id if manager else None, deleted=False,
    )
    db.add(profile)
    db.commit()
    return login, profile


def _auth(user):
    return {"Authorization": f"Bearer {create_jwt_token(str(user.emailID), str(user.user_id))}"}


def _message(response):
    return response.json()["message"]


# --- C-02: no direct deletion -------------------------------------------------------


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.RECRUITER, security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_direct_profile_deletion_is_refused_for_every_role(db, client, level):
    actor, _ = _employee(db, "Actor", "Person", access=level)
    target, profile = _employee(db)

    response = client.delete("/api/1.0/personalDetails", params={"employee_code": profile.employee_code},
                             headers=_auth(actor))

    assert response.status_code == 410
    assert "removal request" in _message(response)
    db.refresh(profile)
    db.refresh(target)
    assert profile.deleted is False
    assert target.status == 1 and target.deleted is False
    assert db.query(nc_employee_removal_request).count() == 0  # nothing is raised implicitly


def test_direct_profile_deletion_requires_login(client):
    assert client.delete("/api/1.0/personalDetails", params={"employee_code": 1}).status_code in (401, 403)


def test_removal_still_works_through_request_and_approval_and_keeps_state_consistent(db, client):
    hr = _login(db, security.HR_ADMIN)
    boss = _login(db, security.ORGANIZATION_ADMIN, "Anu", "Admin")
    manager, manager_profile = _employee(db, "Meera", "Lead")
    report, report_profile = _employee(db, "Ravi", "Dev", manager=manager)
    db.commit()

    # A manager with an active direct report cannot be removed: the workflow refuses.
    blocked = client.post(f"/api/1.0/hr/employees/{manager.user_id}/removal-requests",
                          json={"reason": "Resigned"}, headers=_auth(hr))
    assert blocked.status_code == 409

    raised = client.post(f"/api/1.0/hr/employees/{report.user_id}/removal-requests",
                         json={"reason": "Resigned", "last_working_date": "2026-12-31"}, headers=_auth(hr))
    assert raised.status_code == 201, raised.text
    db.refresh(report)
    assert report.status == 1 and report.deleted is False  # pending: nothing changes yet

    approved = client.post(f"/api/1.0/admin/removal-requests/{raised.json()['request_id']}/approve",
                           json={"note": "OK"}, headers=_auth(boss))
    assert approved.status_code == 200, approved.text
    db.refresh(report)
    db.refresh(report_profile)
    db.refresh(manager_profile)
    # Login and profile change together; the manager is untouched.
    assert report.status == 0 and report.deleted is True
    assert report_profile.deleted is True
    assert manager_profile.deleted is False


# --- C-03: job-role authorization ---------------------------------------------------


def _job_body(job_code, **overrides):
    now = datetime.now(timezone.utc).isoformat()
    body = {
        "job_code": str(job_code), "tid": str(uuid.uuid4()), "job_role": "Engineer",
        "job_responsiblities": "Builds things", "project_code": "", "client_name": "",
        "status": 1, "created_by": str(uuid.uuid4()), "created_at": now,
        "updated_by": str(uuid.uuid4()), "f1": 0, "f2": False,
    }
    body.update(overrides)
    return body


def _job_role(db, profile, *, status=1, creator=None):
    row = nc_job_role(job_code=profile.job_code, job_role="Analyst", job_responsiblities="Reports",
                      tid=uuid.uuid4(), status=status, created_by=creator.user_id if creator else None)
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("level", [security.RECRUITER, security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_allowed_roles_assign_a_job_role_to_an_existing_employee(db, client, level):
    editor = _login(db, level)
    _, profile = _employee(db)
    project = nc_project(project_Name="Apollo", project_status=1)
    customer = nc_client(client_status=1)
    db.add_all([project, customer])
    db.commit()

    response = client.post("/api/1.0/addJobDetails", headers=_auth(editor), json=_job_body(
        profile.job_code, project_code=str(project.project_code), client_code=str(customer.client_code),
    ))

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "success"
    row = db.query(nc_job_role).filter(nc_job_role.job_code == profile.job_code).one()
    assert row.status == 1 and row.created_by == editor.user_id
    assert row.project_code == project.project_code and row.client_code == customer.client_code

    again = client.post("/api/1.0/addJobDetails", headers=_auth(editor), json=_job_body(profile.job_code))
    assert again.status_code == 200 and again.json() == {"message": "member is already asigned a job role"}


@pytest.mark.parametrize("level", [security.EMPLOYEE])
def test_employees_cannot_create_or_change_job_roles_or_probe_them(db, client, level):
    actor, actor_profile = _employee(db, "Actor", "Person", access=level)
    _, profile = _employee(db)
    existing = _job_role(db, profile)
    calls = [
        ("post", "/api/1.0/addJobDetails", _job_body(profile.job_code)),
        ("post", "/api/1.0/addJobDetails", _job_body(actor_profile.job_code)),  # not even for themselves
        ("put", "/api/1.0/inactivateJobRole", {"tid": str(existing.tid)}),
        ("put", "/api/1.0/activateJobRole", {"tid": str(existing.tid)}),
        ("put", "/api/1.0/updateJobCode", {"tid": str(existing.tid), "job_code": str(actor_profile.job_code)}),
    ]
    # A role that exists and one that does not get the same answer: nothing leaks.
    for path in ("/api/1.0/inactivateJobRole", "/api/1.0/activateJobRole"):
        calls.append(("put", path, {"tid": str(uuid.uuid4())}))
    for method, path, body in calls:
        response = getattr(client, method)(path, json=body, headers=_auth(actor))
        assert response.status_code == 403, (path, response.text)
        assert "not found" not in response.text and "already" not in response.text
    db.refresh(existing)
    assert existing.status == 1 and existing.job_code == profile.job_code
    assert db.query(nc_job_role).count() == 1


def test_job_code_must_belong_to_an_existing_active_employee(db, client):
    editor = _login(db, security.ORGANIZATION_ADMIN)
    _, removed = _employee(db, "Gone", "Person")
    removed.deleted = True
    db.commit()

    unknown = client.post("/api/1.0/addJobDetails", headers=_auth(editor), json=_job_body(uuid.uuid4()))
    deleted = client.post("/api/1.0/addJobDetails", headers=_auth(editor), json=_job_body(removed.job_code))
    assert (unknown.status_code, _message(unknown)) == (404, "Employee not found")
    assert (deleted.status_code, _message(deleted)) == (404, "Employee not found")

    _, profile = _employee(db)
    bad_project = client.post("/api/1.0/addJobDetails", headers=_auth(editor),
                              json=_job_body(profile.job_code, project_code="not-a-uuid"))
    missing_project = client.post("/api/1.0/addJobDetails", headers=_auth(editor),
                                  json=_job_body(profile.job_code, project_code=str(uuid.uuid4())))
    missing_client = client.post("/api/1.0/addJobDetails", headers=_auth(editor),
                                 json=_job_body(profile.job_code, client_code=str(uuid.uuid4())))
    assert (bad_project.status_code, _message(bad_project)) == (422, "project_code is not a valid id")
    assert (missing_project.status_code, _message(missing_project)) == (422, "Project not found")
    assert (missing_client.status_code, _message(missing_client)) == (422, "Client not found")
    assert db.query(nc_job_role).count() == 0


@pytest.mark.parametrize("level", [security.RECRUITER, security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_status_rules_for_activate_inactivate_and_update_job_code(db, client, level):
    editor = _login(db, level)
    _, first = _employee(db, "First", "Holder")
    _, second = _employee(db, "Second", "Holder")
    _, gone = _employee(db, "Gone", "Holder")
    gone.deleted = True
    db.commit()
    role = _job_role(db, first)
    put = lambda path, body: client.put(f"/api/1.0/{path}", json=body, headers=_auth(editor))

    # An assigned (active) role cannot be moved to someone else.
    moved_active = put("updateJobCode", {"tid": str(role.tid), "job_code": str(second.job_code)})
    assert moved_active.json()["status"] == "failure"
    assert put("activateJobRole", {"tid": str(role.tid)}).json()["message"] == "Job Role already active"

    assert put("inactivateJobRole", {"tid": str(role.tid)}).json()["status"] == "success"
    assert put("inactivateJobRole", {"tid": str(role.tid)}).json()["message"] == "Job Role already inactive"

    # An inactive role can be moved, but only to an existing, not-deleted employee.
    assert put("updateJobCode", {"tid": str(role.tid), "job_code": "nope"}).status_code == 422
    assert put("updateJobCode", {"tid": str(role.tid), "job_code": str(uuid.uuid4())}).status_code == 404
    assert put("updateJobCode", {"tid": str(role.tid), "job_code": str(gone.job_code)}).status_code == 404
    moved = put("updateJobCode", {"tid": str(role.tid), "job_code": str(second.job_code)})
    assert moved.status_code == 200 and moved.json()["status"] == "success"
    db.refresh(role)
    assert role.job_code == second.job_code and role.status == 0

    assert put("activateJobRole", {"tid": str(role.tid)}).json()["message"] == "Job role now active"
    assert put("inactivateJobRole", {"tid": str(uuid.uuid4())}).status_code == 404  # editors do get 404


# --- H-01: no internal details in responses -----------------------------------------


def _boom(*args, **kwargs):
    raise RuntimeError(SECRET)


@pytest.mark.parametrize(
    "target, method, path, kwargs, message",
    [
        ("endpoints.bankDetails.resolve_employee", "get", "/api/1.0/getBankDetails", {}, "Error getting bank details"),
        ("endpoints.education.resolve_employee", "get", "/api/1.0/getEducation", {}, "Error fetching education"),
        ("endpoints.nominee.resolve_employee", "get", "/api/1.0/getNominees", {}, "Error fetching nominees"),
        ("endpoints.identification.resolve_employee", "get", "/api/1.0/getIdentification", {},
         "Error fetching identification"),
        ("endpoints.jobDetails.jsonable_encoder", "get", "/api/1.0/getJobDetails", {}, "Error fetching job details"),
    ],
)
def test_unexpected_errors_are_logged_but_never_returned(db, client, monkeypatch, caplog, target, method, path,
                                                         kwargs, message):
    user, profile = _employee(db)
    _job_role(db, profile)
    monkeypatch.setattr(target, _boom)

    with caplog.at_level(logging.ERROR, logger="nucleus.api"):
        response = getattr(client, method)(path, headers=_auth(user), **kwargs)

    assert response.status_code == 500
    body = response.json()
    assert body["message"] == message and body["code"] == "http_500" and body["request_id"]
    for leaked in ("SELECT", "nc_identification", "hunter2", ".env", "RuntimeError", "Traceback"):
        assert leaked not in response.text
    logged = [r for r in caplog.records if r.getMessage() == message]
    assert logged and logged[0].exc_info and SECRET in str(logged[0].exc_info[1])


def test_admin_create_user_failure_is_generic(db, client, monkeypatch):
    admin = _login(db, security.ORGANIZATION_ADMIN)
    db.commit()
    monkeypatch.setattr("endpoints.user.hash_password", _boom)
    response = client.post("/api/1.0/create-user", headers=_auth(admin), json={
        "accessLevel": 1, "member_email": "new.person@example.com", "member_password": "Str0ng-pass",
        "firstName": "New", "lastName": "Person", "status": 1,
    })
    assert response.status_code == 500 and _message(response) == "Error creating user"
    assert "hunter2" not in response.text and "SELECT" not in response.text


def test_missing_encryption_key_does_not_name_the_setting(db, client, monkeypatch, caplog):
    from services.personal_info import _fernet

    monkeypatch.delenv("DATA_ENCRYPTION_KEY", raising=False)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(Exception) as raised:
            _fernet()
    assert raised.value.status_code == 500
    assert raised.value.detail == "Secure data storage is unavailable"
    assert "DATA_ENCRYPTION_KEY" not in raised.value.detail
    assert any("DATA_ENCRYPTION_KEY is not configured" in r.getMessage() for r in caplog.records)


def test_safe_validation_messages_and_status_codes_are_kept(db, client):
    user, _ = _employee(db)
    aadhaar = client.post("/api/1.0/addIdentification", headers=_auth(user),
                          json={"id_type": "AADHAAR", "id_number": "123"})
    assert aadhaar.status_code == 422 and aadhaar.json()["code"] == "validation_error"
    assert "Aadhaar must be a 12 digit number" in aadhaar.text

    document = client.post("/api/1.0/employeeDocuments", headers=_auth(user), data={"document_type": "bogus"},
                           files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")})
    assert (document.status_code, _message(document)) == (422, "Invalid document_type")

    # Expected 4xx answers are unchanged.
    assert client.get("/api/1.0/getBankDetails", params={"employee_code": 1}, headers=_auth(user)).status_code == 403


def test_no_endpoint_returns_exception_text_in_a_500():
    """Regression guard over every endpoint module, not just the ones exercised above."""
    leak = re.compile(r'status_code=500,\s*detail=(f"[^"]*\{(str\()?(e|exc|err|error|ex)\)?\}|str\()')
    offenders = []
    for path in sorted((ROOT / "endpoints").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        offenders += [f"{path.name}:{source[:m.start()].count(chr(10)) + 1}" for m in leak.finditer(source)]
    assert offenders == []
