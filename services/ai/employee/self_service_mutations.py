"""Confirmed employee self-service writes (contact + name-change request)."""

from __future__ import annotations

from services.employee.name_change import serialize_name_change, submit_name_change_request
from services.employee.self_service import contact_payload_dict, update_own_contact
from services.personal_info import resolve_employee, work_email_for
import security

UPDATE_OWN_CONTACT = "update_own_contact"
SUBMIT_NAME_CHANGE_REQUEST = "submit_name_change_request"


def update_own_contact_confirmed(session, member_id, arguments: dict) -> dict:
    """Apply a confirmed self-service contact update and return the persisted row."""
    current_user = {"member_id": str(member_id)}
    security.get_request_user(current_user, session)
    payload = {
        key: value
        for key, value in arguments.items()
        if key in {
            "personal_email",
            "mobile_number",
            "alternate_contact_number",
            "current_address_line1",
            "current_address_line2",
            "current_city",
            "current_state",
            "current_country",
            "current_postal_code",
            "permanent_address_line1",
            "permanent_address_line2",
            "permanent_city",
            "permanent_state",
            "permanent_country",
            "permanent_postal_code",
            "same_as_current",
        }
        and value is not None
    }
    row = update_own_contact(session, current_user=current_user, payload=payload)
    session.flush()
    return {
        "updated": True,
        "contact": contact_payload_dict(row),
        "verified_mobile_number": row.mobile_number,
        "verified_personal_email": row.personal_email,
    }


def submit_name_change_request_confirmed(session, member_id, arguments: dict) -> dict:
    """Submit a confirmed legal name-change request; does not change the live name."""
    current_user = {"member_id": str(member_id)}
    security.get_request_user(current_user, session)
    row = submit_name_change_request(
        session,
        current_user=current_user,
        first_name=str(arguments["first_name"]),
        last_name=str(arguments["last_name"]),
        middle_name=arguments.get("middle_name"),
        employee_note=arguments.get("employee_note"),
    )
    session.flush()
    employee = resolve_employee(current_user, session, None)
    return {
        "submitted": True,
        "request": serialize_name_change(row),
        "current_full_name": employee.full_name,
        "work_email": work_email_for(session, employee),
    }


SELF_SERVICE_HANDLERS = {
    UPDATE_OWN_CONTACT: update_own_contact_confirmed,
    SUBMIT_NAME_CHANGE_REQUEST: submit_name_change_request_confirmed,
}
