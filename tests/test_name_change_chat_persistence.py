"""Name-change decisions persist from chat and from REST.

These tests use a real on-disk SQLite database. Every assertion about state
reads it back through a new session after the acting session has closed, so
a change that was only staged in memory and never committed fails the test.
"""

from __future__ import annotations

import json
import os
import uuid

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET", "test-secret-for-name-change-persistence")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Uuid, create_engine, select
from sqlalchemy.orm import sessionmaker

import models.leaves  # noqa: F401  (registers nc_notification and its FK targets)
import security
from database import Base, get_db
from models.employeeDetails import nc_EmployeeDetails
from models.employee_name_change import nc_employee_name_change_request
from models.leave_notification import nc_notification
from models.profileChange import nc_ProfileChange
from models.user import nc_user
from services.ai.employee.tools import employee_tools
from services.employee import name_change as name_change_service

APPROVE = "approve_name_change_request"
REJECT = "reject_name_change_request"

_TABLES = [
    nc_user.__table__,
    nc_EmployeeDetails.__table__,
    nc_employee_name_change_request.__table__,
    nc_ProfileChange.__table__,
    nc_notification.__table__,
]


@pytest.fixture(autouse=True)
def _sqlite_accepts_string_uuids(monkeypatch):
    """Let SQLite bind string UUIDs, as PostgreSQL's native UUID type does.

    The JWT payload carries ``member_id`` as a string and the application
    compares it to UUID columns. PostgreSQL accepts that; SQLAlchemy's
    character-based UUID binding for SQLite calls ``.hex`` and would fail.
    """
    original = Uuid.bind_processor

    def bind_processor(self, dialect):
        process = original(self, dialect)
        if process is None or not self.as_uuid:
            return process

        def coerce(value):
            if isinstance(value, str):
                value = uuid.UUID(value)
            return process(value)

        return coerce

    monkeypatch.setattr(Uuid, "bind_processor", bind_processor)


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'name_change.db'}")
    Base.metadata.create_all(engine, tables=_TABLES)
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture()
def seeded(factory):
    """An HR Admin, a plain employee, and one pending name-change request."""
    hr_id, employee_user_id, job_code, request_id = (uuid.uuid4() for _ in range(4))
    with factory() as session:
        session.add_all([
            nc_user(user_id=hr_id, user_code=1, accessLevel=security.HR_ADMIN,
                    emailID="hr@example.test", firstName="Hana", lastName="Admin", deleted=False),
            nc_user(user_id=employee_user_id, user_code=2, accessLevel=security.EMPLOYEE,
                    emailID="ada@example.test", firstName="Ada", lastName="Lovelace", deleted=False),
        ])
        session.flush()
        session.add(nc_EmployeeDetails(
            job_code=job_code, employee_code=1001, user_id=employee_user_id,
            first_name="Ada", last_name="Lovelace", full_name="Ada Lovelace", deleted=False,
        ))
        session.flush()
        session.add(nc_employee_name_change_request(
            request_id=request_id, job_code=job_code, employee_user_id=employee_user_id,
            current_first_name="Ada", current_last_name="Lovelace",
            proposed_first_name="Augusta", proposed_middle_name="Ada", proposed_last_name="King",
            status="pending", requested_by=employee_user_id,
        ))
        session.commit()
    return {
        "hr": {"member_id": str(hr_id)},
        "hr_id": hr_id,
        "employee": {"member_id": str(employee_user_id)},
        "employee_user_id": employee_user_id,
        "job_code": job_code,
        "request_id": request_id,
    }


def _chat_tools(session, current_user) -> dict:
    return {item.name: item for item in employee_tools(current_user, session)}


def _run_tool(factory, current_user, name, request_id, *, prepare=None) -> dict:
    """Run one chat tool on its own request session, then close that session."""
    session = factory()
    try:
        tools = _chat_tools(session, current_user)
        if prepare is not None:
            prepare(session)
        return json.loads(tools[name].invoke({"request_id": str(request_id)}))
    finally:
        session.close()


def _state(factory, seeded) -> dict:
    """Read the stored state through a fresh session."""
    with factory() as session:
        request = session.get(nc_employee_name_change_request, seeded["request_id"])
        employee = session.get(nc_EmployeeDetails, seeded["job_code"])
        audits = session.scalars(select(nc_ProfileChange)).all()
        notices = session.scalars(
            select(nc_notification).where(
                nc_notification.recipient_user_id == seeded["employee_user_id"]
            )
        ).all()
        return {
            "status": request.status,
            "decided_by": request.decided_by,
            "decided_at": request.decided_at,
            "decision_note": request.decision_note,
            "name": (employee.first_name, employee.middle_name, employee.last_name, employee.full_name),
            "employee_updated_by": employee.updated_by,
            "audits": [(row.entity, row.record_id, list(row.changed_fields), row.actor) for row in audits],
            "notices": [(row.notification_type, row.module, row.resource_key) for row in notices],
        }


def _assert_untouched(state) -> None:
    assert state["status"] == "pending"
    assert state["decided_by"] is None
    assert state["decided_at"] is None
    assert state["name"] == ("Ada", None, "Lovelace", "Ada Lovelace")
    assert state["audits"] == []
    assert state["notices"] == []


# --- chat approval and rejection persist ------------------------------------


def test_chat_approval_persists_new_legal_name_and_approved_status(factory, seeded):
    result = _run_tool(factory, seeded["hr"], APPROVE, seeded["request_id"])

    assert result["message"] == "Name-change request approved."
    assert result["request"]["status"] == "approved"
    state = _state(factory, seeded)
    assert state["name"] == ("Augusta", "Ada", "King", "Augusta Ada King")
    assert state["status"] == "approved"
    assert state["decided_by"] == seeded["hr_id"]
    assert state["decided_at"] is not None
    assert state["employee_updated_by"] == seeded["hr_id"]


def test_chat_approval_preserves_audit_and_notification(factory, seeded):
    _run_tool(factory, seeded["hr"], APPROVE, seeded["request_id"])

    state = _state(factory, seeded)
    entities = {(entity, record_id): fields for entity, record_id, fields, _ in state["audits"]}
    employee_fields = entities[("employee", str(seeded["job_code"]))]
    assert set(employee_fields) == {"first_name", "middle_name", "last_name", "full_name"}
    request_fields = entities[("name_change_request", str(seeded["request_id"]))]
    assert request_fields[0] == "approved"
    assert {actor for *_, actor in state["audits"]} == {seeded["hr_id"]}
    assert state["notices"] == [
        ("name_change_approved", "employee_details", f"name_change_decision:{seeded['request_id']}")
    ]


def test_chat_rejection_persists_rejected_status_and_keeps_name(factory, seeded):
    result = _run_tool(factory, seeded["hr"], REJECT, seeded["request_id"])

    assert result["message"] == "Name-change request rejected."
    state = _state(factory, seeded)
    assert state["status"] == "rejected"
    assert state["decided_by"] == seeded["hr_id"]
    assert state["name"] == ("Ada", None, "Lovelace", "Ada Lovelace")
    assert [(e, f) for e, _, f, _ in state["audits"]] == [("name_change_request", ["rejected"])]
    assert state["notices"] == [
        ("name_change_rejected", "employee_details", f"name_change_decision:{seeded['request_id']}")
    ]


def test_chat_decision_on_already_decided_request_reports_failure(factory, seeded):
    _run_tool(factory, seeded["hr"], APPROVE, seeded["request_id"])

    result = _run_tool(factory, seeded["hr"], REJECT, seeded["request_id"])

    assert "message" not in result
    assert result["error"] == "The name-change request could not be rejected."
    assert _state(factory, seeded)["status"] == "approved"


# --- failures do not report success and leave nothing behind -----------------


@pytest.mark.parametrize("name, fallback", [
    (APPROVE, "The name-change request could not be approved."),
    (REJECT, "The name-change request could not be rejected."),
])
def test_failed_commit_reports_failure_and_rolls_back(factory, seeded, name, fallback):
    def _failing_commit(session):
        def _commit():
            raise RuntimeError("simulated commit failure")

        session.commit = _commit

    result = _run_tool(factory, seeded["hr"], name, seeded["request_id"], prepare=_failing_commit)

    assert result == {"error": fallback}
    _assert_untouched(_state(factory, seeded))


def test_failure_after_changes_are_staged_rolls_everything_back(factory, seeded, monkeypatch):
    def _broken_notify(*_args, **_kwargs):
        raise RuntimeError("simulated notification failure")

    # Raises after the name, status and audit rows are staged on the session.
    monkeypatch.setattr(name_change_service, "_notify_employee", _broken_notify)

    result = _run_tool(factory, seeded["hr"], APPROVE, seeded["request_id"])

    assert result == {"error": "The name-change request could not be approved."}
    _assert_untouched(_state(factory, seeded))


# --- authorization ----------------------------------------------------------


def test_employee_is_not_offered_decision_tools(factory, seeded):
    with factory() as session:
        names = set(_chat_tools(session, seeded["employee"]))
    assert APPROVE not in names
    assert REJECT not in names


@pytest.mark.parametrize("name", [APPROVE, REJECT])
@pytest.mark.parametrize("revoke", ["demoted", "deleted"])
def test_authorization_is_rechecked_when_the_decision_runs(factory, seeded, name, revoke):
    """Tools built for an HR Admin refuse once that access is gone."""

    def _revoke_access(_session):
        # A separate committed change, as if made by another request.
        with factory() as other:
            user = other.get(nc_user, seeded["hr_id"])
            if revoke == "demoted":
                user.accessLevel = security.EMPLOYEE
            else:
                user.deleted = True
            other.commit()

    result = _run_tool(factory, seeded["hr"], name, seeded["request_id"], prepare=_revoke_access)

    assert "message" not in result
    assert "error" in result
    _assert_untouched(_state(factory, seeded))


@pytest.mark.parametrize("decide", [name_change_service.approve_name_change, name_change_service.reject_name_change])
def test_service_refuses_non_hr_actor(factory, seeded, decide):
    with factory() as session:
        with pytest.raises(Exception) as exc:
            decide(session, current_user=seeded["employee"], request_id=seeded["request_id"])
        assert getattr(exc.value, "status_code", None) == 403
    _assert_untouched(_state(factory, seeded))


# --- REST routes keep working -----------------------------------------------


@pytest.fixture()
def rest_client(factory):
    from main import app

    def _db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    actor = {}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[security.get_current_user] = lambda: actor["user"]
    with TestClient(app) as client:
        yield client, actor
    app.dependency_overrides.clear()


def test_rest_approval_still_persists(rest_client, factory, seeded):
    client, actor = rest_client
    actor["user"] = seeded["hr"]

    response = client.post(
        f"/api/1.0/hr/name-change-requests/{seeded['request_id']}/approve",
        json={"decisionNote": "Documents verified"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert body["message"] == "Name-change request approved"
    assert body["request"]["status"] == "approved"
    state = _state(factory, seeded)
    assert state["status"] == "approved"
    assert state["decision_note"] == "Documents verified"
    assert state["name"] == ("Augusta", "Ada", "King", "Augusta Ada King")
    assert [n[0] for n in state["notices"]] == ["name_change_approved"]


def test_rest_rejection_still_persists(rest_client, factory, seeded):
    client, actor = rest_client
    actor["user"] = seeded["hr"]

    response = client.post(f"/api/1.0/hr/name-change-requests/{seeded['request_id']}/reject")

    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "Name-change request rejected"
    assert body["request"]["status"] == "rejected"
    state = _state(factory, seeded)
    assert state["status"] == "rejected"
    assert state["name"] == ("Ada", None, "Lovelace", "Ada Lovelace")
    assert [n[0] for n in state["notices"]] == ["name_change_rejected"]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_rest_refuses_non_hr_actor(rest_client, factory, seeded, action):
    client, actor = rest_client
    actor["user"] = seeded["employee"]

    response = client.post(f"/api/1.0/hr/name-change-requests/{seeded['request_id']}/{action}")

    assert response.status_code == 403
    _assert_untouched(_state(factory, seeded))
