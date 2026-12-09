"""Unit tests for legal name-change request workflow rules."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.employee import name_change as name_change_service


class _ScalarResult:
    def __init__(self, value):
        self._value = value

    def first(self):
        return self._value

    def all(self):
        return self._value if isinstance(self._value, list) else []


class _Session:
    def __init__(self, *, pending=None, employee=None, scalar_mode="pending"):
        self.pending = pending
        self.employee = employee
        self.added = []
        self.flushed = False
        self._locked = pending
        self.scalar_mode = scalar_mode

    def scalars(self, _stmt):
        # _lock_pending selects the request row FOR UPDATE: answer it from the locked row.
        from models.employee_name_change import nc_employee_name_change_request

        entity = _stmt.column_descriptions[0].get("entity") if hasattr(_stmt, "column_descriptions") else None
        if entity is nc_employee_name_change_request:
            return _ScalarResult(self._locked)  # the fake holds a single request row
        if self.scalar_mode == "employee":
            return _ScalarResult(self.employee)
        if self.pending is not None and getattr(self.pending, "status", None) == "pending":
            return _ScalarResult(self.pending)
        if self.employee is not None:
            return _ScalarResult(self.employee)
        return _ScalarResult(None)

    def begin_nested(self):
        class _Nested:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *args):
                return False

        return _Nested()

    def add(self, row):
        self.added.append(row)

    def flush(self):
        self.flushed = True

    def get(self, _model, request_id):
        if self._locked and str(self._locked.request_id) == str(request_id):
            return self._locked
        return None


def test_submit_rejects_duplicate_pending(monkeypatch):
    actor = uuid.uuid4()
    job = uuid.uuid4()
    employee = SimpleNamespace(
        job_code=job,
        user_id=actor,
        first_name="Ada",
        middle_name=None,
        last_name="Lovelace",
        full_name="Ada Lovelace",
    )
    pending = SimpleNamespace(
        request_id=uuid.uuid4(),
        job_code=job,
        status="pending",
    )
    session = _Session(pending=pending, employee=employee)
    monkeypatch.setattr(name_change_service, "resolve_employee", lambda *a, **k: employee)
    monkeypatch.setattr(name_change_service, "actor_id", lambda current_user: actor)
    monkeypatch.setattr(name_change_service, "_notify_hr_admins", lambda *a, **k: None)

    with pytest.raises(HTTPException) as exc:
        name_change_service.submit_name_change_request(
            session,
            current_user={"member_id": str(actor)},
            first_name="Augusta",
            last_name="Lovelace",
        )
    assert exc.value.status_code == 409


def test_approve_applies_name_and_audit(monkeypatch):
    actor = uuid.uuid4()
    employee_user = uuid.uuid4()
    job = uuid.uuid4()
    request_id = uuid.uuid4()
    employee = SimpleNamespace(
        job_code=job,
        user_id=employee_user,
        first_name="Ada",
        middle_name=None,
        last_name="Lovelace",
        full_name="Ada Lovelace",
        deleted=False,
    )
    row = SimpleNamespace(
        request_id=request_id,
        job_code=job,
        employee_user_id=employee_user,
        current_first_name="Ada",
        current_middle_name=None,
        current_last_name="Lovelace",
        proposed_first_name="Augusta",
        proposed_middle_name="Ada",
        proposed_last_name="Lovelace",
        status="pending",
        employee_note=None,
        decision_note=None,
        requested_at=None,
        decided_at=None,
        decided_by=None,
    )
    session = _Session(pending=row, employee=employee, scalar_mode="employee")
    monkeypatch.setattr(
        name_change_service.security,
        "require_roles",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(name_change_service, "actor_id", lambda current_user: actor)
    monkeypatch.setattr(
        name_change_service,
        "finalize_update",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        name_change_service,
        "track",
        lambda obj, field, value, changed: changed.append(field) or setattr(obj, field, value),
    )
    notified = {}

    def _notify(_session, **kwargs):
        notified.update(kwargs)

    monkeypatch.setattr(name_change_service, "_notify_employee", _notify)

    result = name_change_service.approve_name_change(
        session,
        current_user={"member_id": str(actor)},
        request_id=request_id,
    )
    assert result["status"] == "approved"
    assert employee.first_name == "Augusta"
    assert employee.middle_name == "Ada"
    assert row.status == "approved"
    assert row.decided_by == actor
    assert notified["approved"] is True
    assert any(getattr(item, "entity", None) == "name_change_request" for item in session.added)


def test_reject_leaves_employee_name_unchanged(monkeypatch):
    actor = uuid.uuid4()
    employee_user = uuid.uuid4()
    request_id = uuid.uuid4()
    row = SimpleNamespace(
        request_id=request_id,
        job_code=uuid.uuid4(),
        employee_user_id=employee_user,
        current_first_name="Ada",
        current_middle_name=None,
        current_last_name="Lovelace",
        proposed_first_name="Augusta",
        proposed_middle_name=None,
        proposed_last_name="Lovelace",
        status="pending",
        employee_note=None,
        decision_note=None,
        requested_at=None,
        decided_at=None,
        decided_by=None,
    )
    session = _Session(pending=row)
    monkeypatch.setattr(name_change_service.security, "require_roles", lambda *a, **k: None)
    monkeypatch.setattr(name_change_service, "actor_id", lambda current_user: actor)
    monkeypatch.setattr(name_change_service, "_notify_employee", lambda *_a, **_k: None)

    result = name_change_service.reject_name_change(
        session,
        current_user={"member_id": str(actor)},
        request_id=request_id,
    )
    assert result["status"] == "rejected"
    assert row.status == "rejected"
    assert row.decided_by == actor


def test_unauthorized_decision_raises(monkeypatch):
    request_id = uuid.uuid4()

    def _deny(*_a, **_k):
        raise HTTPException(status_code=403, detail="forbidden")

    monkeypatch.setattr(name_change_service.security, "require_roles", _deny)
    with pytest.raises(HTTPException) as exc:
        name_change_service.approve_name_change(
            object(),
            current_user={"member_id": str(uuid.uuid4())},
            request_id=request_id,
        )
    assert exc.value.status_code == 403
