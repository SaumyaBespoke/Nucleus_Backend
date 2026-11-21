"""Unit tests for expanded employee profile self-service sections."""

from __future__ import annotations

import uuid
from datetime import date

import pytest
from fastapi import HTTPException

from services.employee.self_service import (
    SELF_SERVICE_DEMOGRAPHICS_FIELDS,
    assert_no_hr_approval_personal_fields,
    update_own_demographics,
)
from services.employee.verification import DOCUMENT_ON_FILE, UNVERIFIED, evidence_verification_status
from services.ai.employee.mutations import EMPLOYEE_HANDLERS
from services.ai.employee.section_mutations import (
    ADD_OWN_EDUCATION,
    ADD_OWN_EMERGENCY,
    UPDATE_OWN_DEMOGRAPHICS,
)


def test_verification_status_is_never_hr_verified():
    assert evidence_verification_status(None) == UNVERIFIED
    assert evidence_verification_status(uuid.uuid4()) == DOCUMENT_ON_FILE
    assert DOCUMENT_ON_FILE != "verified"
    assert UNVERIFIED != "verified"


def test_demographics_fields_exclude_restricted_keys():
    assert "dob" not in SELF_SERVICE_DEMOGRAPHICS_FIELDS
    assert "nationality" not in SELF_SERVICE_DEMOGRAPHICS_FIELDS
    assert "firstName" not in SELF_SERVICE_DEMOGRAPHICS_FIELDS
    assert "gender" in SELF_SERVICE_DEMOGRAPHICS_FIELDS
    assert "maritalStatus" in SELF_SERVICE_DEMOGRAPHICS_FIELDS


def test_hr_approval_fields_blocked():
    with pytest.raises(HTTPException) as exc:
        assert_no_hr_approval_personal_fields({"dob": "2000-01-01"})
    assert exc.value.status_code == 403
    assert "dedicated authorized hr workflow" in str(exc.value.detail).lower()
    assert "not available yet" in str(exc.value.detail).lower()
    with pytest.raises(HTTPException) as exc2:
        assert_no_hr_approval_personal_fields({"nationality": "India"})
    assert exc2.value.status_code == 403
    assert "hr-controlled update path" not in str(exc2.value.detail).lower()


def test_no_authorized_hr_dob_nationality_workflow_exists():
    """DOB/nationality lack a name-change-style request/approval path.

    Broad personal updates must deny these fields for every role. HR must not
    gain silent extra write rights through updatePersonalDetails.
    """
    from services.ai.employee.mutations import EMPLOYEE_HANDLERS as handlers

    assert "update_employee_dob" not in handlers
    assert "update_employee_nationality" not in handlers
    assert "submit_dob_change_request" not in handlers
    assert "approve_dob_change_request" not in handlers


def test_update_own_demographics_rejects_unexpected(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        update_own_demographics(
            object(),
            current_user={"member_id": str(uuid.uuid4())},
            payload={"dob": date(2000, 1, 1)},
        )
    # Schema extra=forbid rejects before ownership checks (same as HTTP/AI paths).
    assert exc.value.status_code == 422


def test_section_handlers_registered():
    assert UPDATE_OWN_DEMOGRAPHICS in EMPLOYEE_HANDLERS
    assert ADD_OWN_EMERGENCY in EMPLOYEE_HANDLERS
    assert ADD_OWN_EDUCATION in EMPLOYEE_HANDLERS


def test_employee_tools_include_section_proposes():
    from services.ai.employee.tools import employee_tools

    class _User:
        accessLevel = 1
        deleted = False

    class _Db:
        user = _User()

    tools = employee_tools({"member_id": str(uuid.uuid4())}, _Db())
    names = {tool.name for tool in tools}
    assert "propose_update_own_demographics" in names
    assert "propose_add_own_emergency_contact" in names
    assert "propose_add_own_education" in names
    assert "propose_add_own_family" in names
    assert "propose_add_own_previous_employment" in names
    assert "propose_add_own_nominee" in names
    assert "read_own_contact" in names
    assert "read_own_demographics" in names
    assert "list_own_family" in names
    assert "list_own_emergency_contacts" in names
    assert "list_own_education" in names
    assert "list_own_previous_employment" in names
    assert "list_own_nominees" in names
