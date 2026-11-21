"""Confirmed own-record profile section writes for the assistant."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

import security
from services.employee.ai_payload_validation import (
    validated_education_create,
    validated_education_update,
    validated_emergency_create,
    validated_emergency_update,
    validated_experience_create,
    validated_experience_update,
    validated_family_create,
    validated_family_update,
    validated_nominee_create,
    validated_nominee_update,
)
from services.employee.profile_sections import (
    add_own_education,
    add_own_emergency,
    add_own_family,
    add_own_nominee,
    add_own_previous_employment,
    delete_own_education,
    delete_own_emergency,
    delete_own_family,
    delete_own_nominee,
    delete_own_previous_employment,
    update_own_education,
    update_own_emergency,
    update_own_family,
    update_own_nominee,
    update_own_previous_employment,
)
from services.employee.self_service import demographics_payload_dict, update_own_demographics

UPDATE_OWN_DEMOGRAPHICS = "update_own_demographics"
ADD_OWN_FAMILY = "add_own_family"
UPDATE_OWN_FAMILY = "update_own_family"
DELETE_OWN_FAMILY = "delete_own_family"
ADD_OWN_EMERGENCY = "add_own_emergency"
UPDATE_OWN_EMERGENCY = "update_own_emergency"
DELETE_OWN_EMERGENCY = "delete_own_emergency"
ADD_OWN_EDUCATION = "add_own_education"
UPDATE_OWN_EDUCATION = "update_own_education"
DELETE_OWN_EDUCATION = "delete_own_education"
ADD_OWN_PREVIOUS_EMPLOYMENT = "add_own_previous_employment"
UPDATE_OWN_PREVIOUS_EMPLOYMENT = "update_own_previous_employment"
DELETE_OWN_PREVIOUS_EMPLOYMENT = "delete_own_previous_employment"
ADD_OWN_NOMINEE = "add_own_nominee"
UPDATE_OWN_NOMINEE = "update_own_nominee"
DELETE_OWN_NOMINEE = "delete_own_nominee"


def _user(member_id) -> dict:
    return {"member_id": str(member_id)}


def _parse_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value)[:10])


def _uuid(value) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def update_own_demographics_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    payload = {
        key: value
        for key, value in arguments.items()
        if key in {"gender", "bloodGroup", "maritalStatus", "spouseName", "marriageDate"}
        and value is not None
    }
    if "marriageDate" in payload:
        payload["marriageDate"] = _parse_date(payload["marriageDate"])
    employee = update_own_demographics(session, current_user=_user(member_id), payload=payload)
    session.flush()
    return {"updated": True, "demographics": demographics_payload_dict(employee)}


def add_own_family_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    payload = validated_family_create(dict(arguments))
    if "dob" in payload:
        payload["dob"] = _parse_date(payload["dob"])
    row = add_own_family(session, current_user=_user(member_id), payload=payload)
    session.flush()
    return {"created": True, "family": row}


def update_own_family_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    cleaned = validated_family_update(dict(arguments))
    tid = _uuid(cleaned["tid"])
    payload = {k: v for k, v in cleaned.items() if k != "tid"}
    if "dob" in payload:
        payload["dob"] = _parse_date(payload["dob"])
    row = update_own_family(session, current_user=_user(member_id), tid=tid, payload=payload)
    session.flush()
    return {"updated": True, "family": row}


def delete_own_family_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    result = delete_own_family(session, current_user=_user(member_id), tid=_uuid(arguments["tid"]))
    session.flush()
    return result


def add_own_emergency_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    payload = validated_emergency_create(dict(arguments))
    row = add_own_emergency(session, current_user=_user(member_id), payload=payload)
    session.flush()
    return {"created": True, "emergency_contact": row}


def update_own_emergency_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    cleaned = validated_emergency_update(dict(arguments))
    tid = _uuid(cleaned["tid"])
    payload = {k: v for k, v in cleaned.items() if k != "tid"}
    row = update_own_emergency(session, current_user=_user(member_id), tid=tid, payload=payload)
    session.flush()
    return {"updated": True, "emergency_contact": row}


def delete_own_emergency_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    result = delete_own_emergency(session, current_user=_user(member_id), tid=_uuid(arguments["tid"]))
    session.flush()
    return result


def add_own_education_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    payload = validated_education_create(dict(arguments))
    if payload.get("document_id"):
        payload["document_id"] = _uuid(payload["document_id"])
    row = add_own_education(session, current_user=_user(member_id), payload=payload)
    session.flush()
    return {"created": True, "education": row}


def update_own_education_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    cleaned = validated_education_update(dict(arguments))
    tid = _uuid(cleaned["tid"])
    payload = {k: v for k, v in cleaned.items() if k != "tid"}
    if payload.get("document_id"):
        payload["document_id"] = _uuid(payload["document_id"])
    row = update_own_education(session, current_user=_user(member_id), tid=tid, payload=payload)
    session.flush()
    return {"updated": True, "education": row}


def delete_own_education_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    result = delete_own_education(session, current_user=_user(member_id), tid=_uuid(arguments["tid"]))
    session.flush()
    return result


def add_own_previous_employment_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    payload = validated_experience_create(dict(arguments))
    payload["start_date"] = _parse_date(payload["start_date"])
    if "end_date" in payload:
        payload["end_date"] = _parse_date(payload.get("end_date"))
    if payload.get("document_id"):
        payload["document_id"] = _uuid(payload["document_id"])
    row = add_own_previous_employment(session, current_user=_user(member_id), payload=payload)
    session.flush()
    return {"created": True, "previous_employment": row}


def update_own_previous_employment_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    cleaned = validated_experience_update(dict(arguments))
    tid = _uuid(cleaned["tid"])
    payload = {k: v for k, v in cleaned.items() if k != "tid"}
    if "start_date" in payload:
        payload["start_date"] = _parse_date(payload["start_date"])
    if "end_date" in payload:
        payload["end_date"] = _parse_date(payload.get("end_date"))
    if payload.get("document_id"):
        payload["document_id"] = _uuid(payload["document_id"])
    row = update_own_previous_employment(
        session, current_user=_user(member_id), tid=tid, payload=payload
    )
    session.flush()
    return {"updated": True, "previous_employment": row}


def delete_own_previous_employment_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    result = delete_own_previous_employment(
        session, current_user=_user(member_id), tid=_uuid(arguments["tid"])
    )
    session.flush()
    return result


def add_own_nominee_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    payload = validated_nominee_create(dict(arguments))
    payload["family_tid"] = _uuid(payload["family_tid"])
    row = add_own_nominee(session, current_user=_user(member_id), payload=payload)
    session.flush()
    return {"created": True, "nominee": row}


def update_own_nominee_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    cleaned = validated_nominee_update(dict(arguments))
    tid = _uuid(cleaned["tid"])
    payload = {k: v for k, v in cleaned.items() if k != "tid"}
    if "family_tid" in payload and payload["family_tid"] is not None:
        payload["family_tid"] = _uuid(payload["family_tid"])
    row = update_own_nominee(session, current_user=_user(member_id), tid=tid, payload=payload)
    session.flush()
    return {"updated": True, "nominee": row}


def delete_own_nominee_confirmed(session, member_id, arguments: dict) -> dict:
    security.get_request_user(_user(member_id), session)
    result = delete_own_nominee(session, current_user=_user(member_id), tid=_uuid(arguments["tid"]))
    session.flush()
    return result


SECTION_HANDLERS = {
    UPDATE_OWN_DEMOGRAPHICS: update_own_demographics_confirmed,
    ADD_OWN_FAMILY: add_own_family_confirmed,
    UPDATE_OWN_FAMILY: update_own_family_confirmed,
    DELETE_OWN_FAMILY: delete_own_family_confirmed,
    ADD_OWN_EMERGENCY: add_own_emergency_confirmed,
    UPDATE_OWN_EMERGENCY: update_own_emergency_confirmed,
    DELETE_OWN_EMERGENCY: delete_own_emergency_confirmed,
    ADD_OWN_EDUCATION: add_own_education_confirmed,
    UPDATE_OWN_EDUCATION: update_own_education_confirmed,
    DELETE_OWN_EDUCATION: delete_own_education_confirmed,
    ADD_OWN_PREVIOUS_EMPLOYMENT: add_own_previous_employment_confirmed,
    UPDATE_OWN_PREVIOUS_EMPLOYMENT: update_own_previous_employment_confirmed,
    DELETE_OWN_PREVIOUS_EMPLOYMENT: delete_own_previous_employment_confirmed,
    ADD_OWN_NOMINEE: add_own_nominee_confirmed,
    UPDATE_OWN_NOMINEE: update_own_nominee_confirmed,
    DELETE_OWN_NOMINEE: delete_own_nominee_confirmed,
}
