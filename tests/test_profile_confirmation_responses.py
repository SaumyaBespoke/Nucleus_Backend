"""Regression: profile confirmation response typing, pre-commit validation, retry."""

from __future__ import annotations

import copy
import hashlib
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from schemas.ai.assistant import (
    ConfirmationResultAdapter,
    validate_confirmation_result,
)
from schemas.ai.profile_confirmations import (
    ConfirmedContactUpdate,
    ConfirmedDemographicsUpdate,
    ConfirmedEducationCreate,
    ConfirmedEmergencyCreate,
    ConfirmedExperienceCreate,
    ConfirmedFamilyCreate,
    ConfirmedNameChangeSubmission,
    ConfirmedNomineeCreate,
    ConfirmedProfileDelete,
)
from services.ai.confirmation import (
    ConfirmationInvalid,
    ConfirmationResponseInvalid,
    argument_digest,
    execute_confirmation,
)
from services.ai.employee.section_mutations import (
    ADD_OWN_EDUCATION,
    ADD_OWN_EMERGENCY,
    ADD_OWN_FAMILY,
    ADD_OWN_NOMINEE,
    ADD_OWN_PREVIOUS_EMPLOYMENT,
    DELETE_OWN_FAMILY,
    UPDATE_OWN_DEMOGRAPHICS,
)
from services.ai.employee.self_service_mutations import (
    SUBMIT_NAME_CHANGE_REQUEST,
    UPDATE_OWN_CONTACT,
)
from services.ai.leave.mutations import HANDLERS, SUBMIT_LEAVE_REQUEST
from services.ai.payroll.mutations import PUBLISH_PAYROLL_RUN


def _job() -> str:
    return str(uuid.uuid4())


def _contact_result() -> dict:
    return {
        "updated": True,
        "contact": {
            "tid": str(uuid.uuid4()),
            "employee_code": 42,
            "job_code": _job(),
            "personal_email": "ada@example.com",
            "mobile_number": "+919876543210",
            "alternate_contact_number": None,
            "current_address_line1": "1 Main",
            "current_address_line2": None,
            "current_city": "Bengaluru",
            "current_state": "KA",
            "current_country": "India",
            "current_postal_code": "560001",
            "permanent_address_line1": "1 Main",
            "permanent_address_line2": None,
            "permanent_city": "Bengaluru",
            "permanent_state": "KA",
            "permanent_country": "India",
            "permanent_postal_code": "560001",
            "same_as_current": True,
            "preferred_communication_language": "English",
        },
        "verified_mobile_number": "+919876543210",
        "verified_personal_email": "ada@example.com",
    }


def _demographics_result() -> dict:
    return {
        "updated": True,
        "demographics": {
            "job_code": _job(),
            "employee_code": 42,
            "gender": "Female",
            "blood_group": "O+",
            "marital_status": "Single",
            "spouse_name": None,
            "marriage_date": None,
        },
    }


def _name_change_result() -> dict:
    return {
        "submitted": True,
        "request": {
            "request_id": str(uuid.uuid4()),
            "job_code": _job(),
            "employee_user_id": str(uuid.uuid4()),
            "current_first_name": "Ada",
            "current_middle_name": None,
            "current_last_name": "Lovelace",
            "proposed_first_name": "Augusta",
            "proposed_middle_name": None,
            "proposed_last_name": "Lovelace",
            "proposed_full_name": "Augusta Lovelace",
            "status": "pending",
            "employee_note": None,
            "decision_note": None,
            "requested_at": "2026-11-21T00:00:00+00:00",
            "decided_at": None,
            "decided_by": None,
        },
        "current_full_name": "Ada Lovelace",
        "work_email": "ada@company.com",
    }


def _family_result() -> dict:
    return {
        "created": True,
        "family": {
            "tid": str(uuid.uuid4()),
            "employee_code": 42,
            "job_code": _job(),
            "full_name": "Parent One",
            "relation_type": "Father",
            "dob": "1970-01-01",
            "gender": "Male",
            "dependent": False,
            "phone": None,
            "occupation": None,
            "address": None,
        },
    }


def _emergency_result() -> dict:
    return {
        "created": True,
        "emergency_contact": {
            "tid": str(uuid.uuid4()),
            "employee_code": 42,
            "job_code": _job(),
            "contact_name": "Emergency",
            "relationship": "Spouse",
            "phone": "+919876543210",
            "is_primary": True,
        },
    }


def _education_result() -> dict:
    return {
        "created": True,
        "education": {
            "tid": str(uuid.uuid4()),
            "employee_code": 42,
            "job_code": _job(),
            "institution": "IIT",
            "degree": "BTech",
            "specialization": "CS",
            "start_year": 2015,
            "end_year": 2019,
            "score": "8.5",
            "score_type": "CGPA",
            "document_id": None,
            "verification_status": "unverified",
        },
    }


def _experience_result() -> dict:
    return {
        "created": True,
        "previous_employment": {
            "tid": str(uuid.uuid4()),
            "employee_code": 42,
            "job_code": _job(),
            "employer": "Acme",
            "designation": "Engineer",
            "start_date": "2020-01-01",
            "end_date": "2022-01-01",
            "currently_working": False,
            "location": "Bengaluru",
            "document_id": None,
            "verification_status": "unverified",
        },
    }


def _nominee_result() -> dict:
    return {
        "created": True,
        "nominee": {
            "tid": str(uuid.uuid4()),
            "employee_code": 42,
            "job_code": _job(),
            "family_tid": str(uuid.uuid4()),
            "scheme": "PF",
            "share_percent": 100,
            "guardian_name": None,
        },
    }


def _delete_result() -> dict:
    return {"tid": str(uuid.uuid4()), "deleted": True}


@pytest.mark.parametrize(
    ("payload", "model_cls"),
    [
        (_contact_result(), ConfirmedContactUpdate),
        (_demographics_result(), ConfirmedDemographicsUpdate),
        (_name_change_result(), ConfirmedNameChangeSubmission),
        (_family_result(), ConfirmedFamilyCreate),
        (_emergency_result(), ConfirmedEmergencyCreate),
        (_education_result(), ConfirmedEducationCreate),
        (_experience_result(), ConfirmedExperienceCreate),
        (_nominee_result(), ConfirmedNomineeCreate),
        (_delete_result(), ConfirmedProfileDelete),
    ],
)
def test_profile_confirmation_payloads_validate(payload, model_cls):
    validated = validate_confirmation_result(payload)
    assert model_cls.model_validate(validated)


def test_leave_and_payroll_confirmation_shapes_still_validate():
    leave = {
        "leave_request_code": uuid.uuid4(),
        "job_code": uuid.uuid4(),
        "type_code": "EL",
        "leave_year": 2026,
        "status": "pending",
        "routed_to": "manager",
        "assigned_approver_user_id": None,
        "start_date": "2026-05-04",
        "end_date": "2026-05-04",
        "total_quantity": "1.0000",
        "is_retroactive": False,
        "is_hr_exception": False,
        "sessions": [
            {
                "leave_request_day_id": uuid.uuid4(),
                "leave_date": "2026-05-04",
                "session": "full",
                "quantity": "1.0000",
            }
        ],
    }
    payroll = {
        "payroll_run_code": uuid.uuid4(),
        "pay_period": "2026-04",
        "lifecycle_status": "published",
        "published_payslip_count": 3,
        "published_at": datetime(2026, 4, 30, tzinfo=timezone.utc),
    }
    validate_confirmation_result(leave)
    validate_confirmation_result(payroll)


def test_invalid_profile_confirmation_payload_raises():
    with pytest.raises(ValidationError):
        ConfirmationResultAdapter.validate_python({"updated": True, "demographics": "bad"})


class _ResultRows:
    def __init__(self, row):
        self._row = row

    def mappings(self):
        return self

    def first(self):
        return self._row


class _ConfirmationStore:
    def __init__(self):
        self.rows = {}
        self.conversations = {}
        self.lock = __import__("threading").Lock()


class _ClaimSession:
    def __init__(self, store, now):
        self.store = store
        self.now = now
        self.committed = False
        self.rolled_back = False
        self.snapshot = None
        self.claimed_hash = None
        self.domain_rows = []

    def execute(self, statement, params=None):
        sql = str(statement)
        params = params or {}
        if "FOR UPDATE" in sql:
            with self.store.lock:
                row = self.store.rows.get(params["token_hash"])
                if (
                    row is None
                    or row["status"] != "pending"
                    or row["expires_at"] <= self.now
                    or row["member_id"] != params["member_id"]
                    or row["conversation_id"] != params["conversation_id"]
                ):
                    return _ResultRows(None)
                self.snapshot = copy.deepcopy(row)
                self.claimed_hash = params["token_hash"]
                document = copy.deepcopy(row["argument_document"])
                row["status"] = "consumed"
                row["argument_document"] = None
                return _ResultRows(
                    {
                        "tool_name": row["tool_name"],
                        "argument_hash": bytes(row["argument_hash"]),
                        "argument_document": document,
                    }
                )
        if "nc_ai_conversation" in sql:
            owner = self.store.conversations.get(params["conversation_id"])
            if owner == params["member_id"]:
                return _ResultRows({"conversation_id": params["conversation_id"]})
            return _ResultRows(None)
        raise AssertionError(sql)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True
        if self.claimed_hash is not None and not self.committed and self.snapshot is not None:
            with self.store.lock:
                self.store.rows[self.claimed_hash] = self.snapshot
            self.claimed_hash = None
            self.snapshot = None
        self.domain_rows.clear()


def _store(member_id, conversation_id, token, document, tool_name):
    store = _ConfirmationStore()
    store.conversations[conversation_id] = member_id
    store.rows[hashlib.sha256(token.encode("utf-8")).digest()] = {
        "member_id": member_id,
        "conversation_id": conversation_id,
        "tool_name": tool_name,
        "argument_hash": argument_digest(document),
        "argument_document": copy.deepcopy(document),
        "status": "pending",
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
    }
    return store


def test_invalid_handler_result_rolls_back_before_commit(monkeypatch):
    member_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    token = "bad-profile-token"
    document = {"gender": "Female"}
    store = _store(member_id, conversation_id, token, document, UPDATE_OWN_DEMOGRAPHICS)
    token_hash = hashlib.sha256(token.encode()).digest()
    writes = {"count": 0}

    def bad_handler(session, mid, arguments):
        writes["count"] += 1
        session.domain_rows.append("demographics-write")
        return {"updated": True, "demographics": "not-valid"}

    monkeypatch.setitem(HANDLERS, UPDATE_OWN_DEMOGRAPHICS, bad_handler)
    session = _ClaimSession(store, datetime.now(timezone.utc))
    with pytest.raises(ConfirmationResponseInvalid):
        execute_confirmation(
            session, member_id=member_id, token=token, conversation_id=conversation_id
        )
    assert writes["count"] == 1
    assert session.committed is False
    assert session.rolled_back is True
    assert session.domain_rows == []
    assert store.rows[token_hash]["status"] == "pending"


def test_valid_profile_confirmation_commits_and_blocks_retry(monkeypatch):
    member_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    token = "good-profile-token"
    document = {"gender": "Female"}
    store = _store(member_id, conversation_id, token, document, UPDATE_OWN_DEMOGRAPHICS)
    token_hash = hashlib.sha256(token.encode()).digest()
    writes = {"count": 0}

    def good_handler(session, mid, arguments):
        writes["count"] += 1
        session.domain_rows.append("demographics-write")
        return _demographics_result()

    monkeypatch.setitem(HANDLERS, UPDATE_OWN_DEMOGRAPHICS, good_handler)
    session = _ClaimSession(store, datetime.now(timezone.utc))
    result = execute_confirmation(
        session, member_id=member_id, token=token, conversation_id=conversation_id
    )
    assert session.committed is True
    assert result["updated"] is True
    assert result["demographics"]["gender"] == "Female"
    assert store.rows[token_hash]["status"] == "consumed"
    assert writes["count"] == 1

    retry = _ClaimSession(store, datetime.now(timezone.utc))
    with pytest.raises(ConfirmationInvalid):
        execute_confirmation(
            retry, member_id=member_id, token=token, conversation_id=conversation_id
        )
    assert writes["count"] == 1
    assert retry.committed is False


@pytest.mark.parametrize(
    ("tool_name", "document", "payload_factory"),
    [
        (UPDATE_OWN_CONTACT, {"mobile_number": "+919876543210"}, _contact_result),
        (SUBMIT_NAME_CHANGE_REQUEST, {"first_name": "Augusta", "last_name": "Lovelace"}, _name_change_result),
        (UPDATE_OWN_DEMOGRAPHICS, {"gender": "Female"}, _demographics_result),
        (ADD_OWN_FAMILY, {"full_name": "Parent"}, _family_result),
        (ADD_OWN_EMERGENCY, {"contact_name": "E"}, _emergency_result),
        (ADD_OWN_EDUCATION, {"institution": "IIT", "degree": "BTech", "start_year": 2015}, _education_result),
        (
            ADD_OWN_PREVIOUS_EMPLOYMENT,
            {"employer": "Acme", "designation": "E", "start_date": "2020-01-01", "currently_working": False},
            _experience_result,
        ),
        (ADD_OWN_NOMINEE, {"family_tid": str(uuid.uuid4()), "scheme": "PF", "share_percent": 100}, _nominee_result),
        (DELETE_OWN_FAMILY, {"tid": str(uuid.uuid4())}, _delete_result),
    ],
)
def test_each_profile_handler_result_type_commits(monkeypatch, tool_name, document, payload_factory):
    member_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    token = f"token-{tool_name}"
    store = _store(member_id, conversation_id, token, document, tool_name)

    def handler(session, mid, arguments):
        return payload_factory()

    monkeypatch.setitem(HANDLERS, tool_name, handler)
    session = _ClaimSession(store, datetime.now(timezone.utc))
    result = execute_confirmation(
        session, member_id=member_id, token=token, conversation_id=conversation_id
    )
    assert session.committed is True
    validate_confirmation_result(result)


def test_leave_confirmation_still_commits_with_pre_validation(monkeypatch):
    from tests.test_nucleus_ai import (
        _ClaimSession as LeaveClaimSession,
        _confirmation_store,
        _leave_document,
        _submitted_request,
    )

    member_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    token = "leave-compat-token"
    store = _confirmation_store(member_id, conversation_id, token, _leave_document())

    def submit(*args, **kwargs):
        return _submitted_request()

    monkeypatch.setattr(
        "services.ai.leave.mutations.security.get_request_user",
        lambda *args, **kwargs: SimpleNamespace(deleted=False),
    )
    monkeypatch.setattr("services.ai.leave.mutations.submit_request", submit)
    session = LeaveClaimSession(store, datetime.now(timezone.utc))
    result = execute_confirmation(
        session, member_id=member_id, token=token, conversation_id=conversation_id
    )
    assert session.committed is True
    assert result["type_code"] == "EL"
    assert SUBMIT_LEAVE_REQUEST in HANDLERS
    assert PUBLISH_PAYROLL_RUN in HANDLERS
