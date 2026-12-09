"""Unit tests for employee self-service field ACL and name-change rules."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from schemas.self_service import SelfServiceContactUpdate
from services.employee.self_service import (
    NAME_SCHEMA_FIELDS,
    SELF_SERVICE_CONTACT_FIELDS,
    assert_employee_cannot_use_personal_update,
    assert_no_direct_name_update,
    assert_no_hr_approval_personal_fields,
    update_own_contact,
)
from services.ai.employee.self_service_mutations import (
    SUBMIT_NAME_CHANGE_REQUEST,
    UPDATE_OWN_CONTACT,
    SELF_SERVICE_HANDLERS,
)
from services.ai.employee.mutations import EMPLOYEE_HANDLERS


def test_self_service_contact_fields_exclude_restricted_keys():
    assert "preferred_communication_language" not in SELF_SERVICE_CONTACT_FIELDS
    assert "dob" not in SELF_SERVICE_CONTACT_FIELDS
    assert "personal_email" in SELF_SERVICE_CONTACT_FIELDS
    assert "mobile_number" in SELF_SERVICE_CONTACT_FIELDS


def test_direct_name_update_blocked():
    with pytest.raises(HTTPException) as exc:
        assert_no_direct_name_update({"firstName": "Ada", "dob": "2000-01-01"})
    assert exc.value.status_code == 403
    assert "name-change request" in str(exc.value.detail).lower()


def test_employee_blocked_from_broad_personal_update(monkeypatch):
    class _User:
        accessLevel = 1

    class _Db:
        pass

    monkeypatch.setattr(
        "services.employee.self_service.security.get_request_user",
        lambda current_user, db: _User(),
    )
    with pytest.raises(HTTPException) as exc:
        assert_employee_cannot_use_personal_update({"member_id": str(uuid.uuid4())}, _Db())
    assert exc.value.status_code == 403


@pytest.mark.parametrize("level, allowed", [(1, False), (2, False), (3, True), (5, True)])
def test_only_hr_admin_and_super_admin_may_use_broad_personal_update(monkeypatch, level, allowed):
    # C-01: HR Admin (5) and Super Admin (3) only; Recruiter (2) and Employee (1) use self-service.
    class _User:
        accessLevel = level

    monkeypatch.setattr(
        "services.employee.self_service.security.get_request_user",
        lambda current_user, db: _User(),
    )
    if allowed:
        assert_employee_cannot_use_personal_update({"member_id": str(uuid.uuid4())}, object())
    else:
        with pytest.raises(HTTPException) as refused:
            assert_employee_cannot_use_personal_update({"member_id": str(uuid.uuid4())}, object())
        assert refused.value.status_code == 403


def test_update_own_contact_rejects_unexpected_fields(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        update_own_contact(
            object(),
            current_user={"member_id": str(uuid.uuid4())},
            payload={"preferred_communication_language": "en"},
        )
    # Schema extra=forbid rejects before ownership checks (same as HTTP/AI paths).
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    "payload",
    [
        {"preferred_communication_language": "en", "mobile_number": "+919876543210"},
        {"dob": "2000-01-01", "mobile_number": "+919876543210"},
        {"nationality": "India", "mobile_number": "+919876543210"},
        {"bank_account": "123456789012", "mobile_number": "+919876543210"},
        {"aadhaar": "999988887777", "mobile_number": "+919876543210"},
        {"pan": "ABCDE1234F", "mobile_number": "+919876543210"},
        {"unexpected_field": "x", "mobile_number": "+919876543210"},
    ],
)
def test_self_service_contact_schema_forbids_unexpected_fields(payload):
    with pytest.raises(ValidationError) as exc:
        SelfServiceContactUpdate.model_validate(payload)
    assert "extra" in str(exc.value).lower() or any(
        "extra" in err.get("type", "") for err in exc.value.errors()
    )


def test_self_service_contact_schema_accepts_approved_fields():
    model = SelfServiceContactUpdate.model_validate(
        {"mobile_number": "+919876543210", "current_city": "Bengaluru"}
    )
    assert model.mobile_number == "+919876543210"
    assert model.model_dump(exclude_unset=True) == {
        "mobile_number": "+919876543210",
        "current_city": "Bengaluru",
    }


def test_cross_employee_dob_and_nationality_blocked_for_recruiter():
    with pytest.raises(HTTPException) as exc:
        assert_no_hr_approval_personal_fields({"dob": "1990-01-01", "gender": "Male"})
    assert exc.value.status_code == 403
    assert "not available yet" in str(exc.value.detail).lower()
    assert "hr-controlled update path" not in str(exc.value.detail).lower()
    with pytest.raises(HTTPException) as exc2:
        assert_no_hr_approval_personal_fields({"nationality": "India", "bloodGroup": "O+"})
    assert exc2.value.status_code == 403
    assert "dedicated authorized hr workflow" in str(exc2.value.detail).lower()


def test_confirmation_handlers_registered():
    assert UPDATE_OWN_CONTACT in EMPLOYEE_HANDLERS
    assert SUBMIT_NAME_CHANGE_REQUEST in EMPLOYEE_HANDLERS
    assert UPDATE_OWN_CONTACT in SELF_SERVICE_HANDLERS
    assert NAME_SCHEMA_FIELDS == {"firstName", "middleName", "lastName"}


def test_employee_tools_include_self_service_proposes():
    from services.ai.employee.tools import employee_tools

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

    tools = employee_tools({"member_id": str(uuid.uuid4())}, _Db())
    names = {tool.name for tool in tools}
    assert "propose_update_own_contact" in names
    assert "propose_name_change_request" in names
    assert "propose_joining_date" not in names
