"""Employee self-service contact and demographic updates with field-level ACL."""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.orm import Session

import security
from models.contactinfo import nc_ContactDetails
from services.personal_info import (
    EMPLOYEE_RECORD_EDITORS,
    ADDRESS_FIELDS,
    actor_id,
    addresses_match,
    finalize_update,
    iso,
    not_deleted,
    resolve_employee,
    track,
)

# Approved self-service contact columns only. Preferred language and other
# contact columns stay out of this path.
SELF_SERVICE_CONTACT_FIELDS = frozenset(
    {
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
)

# Fields that remain blocked on the broad personal-details path for employees.
# Gender / blood / marital / spouse / marriageDate are available via /me/demographics.
RESTRICTED_PERSONAL_FIELDS = frozenset(
    {
        "firstName",
        "middleName",
        "lastName",
        "dob",
        "nationality",
        "fatherName",
        "motherName",
        "isDisabled",
        "disabilityDetail",
        "consentGiven",
    }
)

# Legal name uses the name-change request workflow. DOB and nationality are
# blocked on every personal-update path until a dedicated authorized HR
# workflow exists; that workflow is not available in this release.
HR_APPROVAL_PERSONAL_FIELDS = frozenset(
    {
        "firstName",
        "middleName",
        "lastName",
        "dob",
        "nationality",
    }
)

SELF_SERVICE_DEMOGRAPHICS_FIELDS = frozenset(
    {
        "gender",
        "bloodGroup",
        "maritalStatus",
        "spouseName",
        "marriageDate",
    }
)

DEMOGRAPHICS_COLUMN = {
    "gender": "gender",
    "bloodGroup": "blood_group",
    "maritalStatus": "marital_status",
    "spouseName": "spouse_name",
    "marriageDate": "marriage_date",
}

NAME_SCHEMA_FIELDS = frozenset({"firstName", "middleName", "lastName"})


def assert_no_direct_name_update(provided: dict) -> None:
    """Refuse direct legal-name writes; use the name-change request workflow."""
    blocked = sorted(set(provided) & NAME_SCHEMA_FIELDS)
    if blocked:
        raise HTTPException(
            status_code=403,
            detail="Legal name changes require a name-change request and HR approval.",
        )


def assert_no_hr_approval_personal_fields(provided: dict) -> None:
    """Refuse name, DOB, and nationality on any personal update path.

    Name changes must use the name-change request workflow. DOB and nationality
    stay blocked for every role until a dedicated authorized HR workflow is
    shipped; no alternate write API exists today.
    """
    blocked = sorted(set(provided) & HR_APPROVAL_PERSONAL_FIELDS)
    if not blocked:
        return
    if set(blocked) & NAME_SCHEMA_FIELDS:
        raise HTTPException(
            status_code=403,
            detail="Legal name changes require a name-change request and HR approval.",
        )
    raise HTTPException(
        status_code=403,
        detail=(
            "Date of birth and nationality cannot be updated through this API. "
            "A dedicated authorized HR workflow is required and is not available yet."
        ),
    )


def assert_employee_cannot_use_personal_update(current_user: dict, db: Session) -> None:
    """Only HR Admin and Super Admin may use broad personal-details updates."""
    user = security.get_request_user(current_user, db)
    if user.accessLevel in EMPLOYEE_RECORD_EDITORS:
        return
    raise HTTPException(
        status_code=403,
        detail=(
            "Use contact/demographics self-service, profile photo upload, section "
            "APIs, or a name-change request. Broad personal-details updates are not available."
        ),
    )


def _active_contact(db: Session, job_code):
    return (
        db.query(nc_ContactDetails)
        .filter(nc_ContactDetails.job_code == job_code, not_deleted(nc_ContactDetails.deleted))
        .first()
    )


def _copy_permanent(row: nc_ContactDetails, changed: list) -> None:
    for field in ADDRESS_FIELDS:
        track(row, f"permanent_{field}", getattr(row, f"current_{field}"), changed)


def update_own_contact(
    db: Session,
    *,
    current_user: dict,
    payload: dict,
) -> nc_ContactDetails:
    """Update only approved self-service fields on the caller's contact row.

    Cross-employee updates are refused. Unexpected keys are refused.
    Phone, email, and postal fields are revalidated with the HTTP schema so AI
    and direct writes share the same rules. Invalid values never persist.
    """
    from services.employee.ai_payload_validation import validated_contact_payload

    payload = validated_contact_payload(payload)
    unexpected = sorted(set(payload) - SELF_SERVICE_CONTACT_FIELDS)
    if unexpected:
        raise HTTPException(
            status_code=403,
            detail="Unsupported self-service contact fields: " + ", ".join(unexpected),
        )
    if not payload:
        raise HTTPException(status_code=422, detail="At least one contact field is required")

    # Always resolve the signed-in employee's own profile (no employee_code).
    employee = resolve_employee(current_user, db, None)
    actor = actor_id(current_user)
    if employee.user_id is None or str(employee.user_id) != str(actor):
        raise HTTPException(status_code=403, detail="Not allowed to update this contact record")

    current = _active_contact(db, employee.job_code)
    if current is None:
        raise HTTPException(status_code=404, detail="contact details do not exist")

    changed: list[str] = []
    for column, value in payload.items():
        if column == "same_as_current":
            continue
        track(current, column, value, changed)
    if payload.get("same_as_current"):
        _copy_permanent(current, changed)
    finalize_update(current, changed, actor, "contact", current.tid, db)
    return current


def get_own_contact(db: Session, *, current_user: dict) -> dict:
    """Read the signed-in employee's approved contact fields."""
    employee = resolve_employee(current_user, db, None)
    actor = actor_id(current_user)
    if employee.user_id is None or str(employee.user_id) != str(actor):
        raise HTTPException(status_code=403, detail="Not allowed to read this contact record")
    current = _active_contact(db, employee.job_code)
    if current is None:
        raise HTTPException(status_code=404, detail="contact details do not exist")
    return contact_payload_dict(current)


def get_own_demographics(db: Session, *, current_user: dict) -> dict:
    """Read gender, blood group, and marital fields for the signed-in employee."""
    employee = resolve_employee(current_user, db, None)
    actor = actor_id(current_user)
    if employee.user_id is None or str(employee.user_id) != str(actor):
        raise HTTPException(status_code=403, detail="Not allowed to read this profile")
    return demographics_payload_dict(employee)


def contact_payload_dict(row: nc_ContactDetails) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "personal_email": row.personal_email,
        "mobile_number": row.mobile_number,
        "alternate_contact_number": row.alternate_contact_number,
        "current_address_line1": row.current_address_line1,
        "current_address_line2": row.current_address_line2,
        "current_city": row.current_city,
        "current_state": row.current_state,
        "current_country": row.current_country,
        "current_postal_code": row.current_postal_code,
        "permanent_address_line1": row.permanent_address_line1,
        "permanent_address_line2": row.permanent_address_line2,
        "permanent_city": row.permanent_city,
        "permanent_state": row.permanent_state,
        "permanent_country": row.permanent_country,
        "permanent_postal_code": row.permanent_postal_code,
        "same_as_current": addresses_match(row),
        "preferred_communication_language": row.preferred_communication_language,
    }


def demographics_payload_dict(employee) -> dict:
    return {
        "job_code": str(employee.job_code),
        "employee_code": employee.employee_code,
        "gender": employee.gender,
        "blood_group": employee.blood_group,
        "marital_status": employee.marital_status,
        "spouse_name": employee.spouse_name,
        "marriage_date": iso(employee.marriage_date),
    }


def update_own_demographics(
    db: Session,
    *,
    current_user: dict,
    payload: dict,
):
    """Update only approved demographic fields on the caller's employee row."""
    from services.employee.ai_payload_validation import validated_demographics_payload

    payload = validated_demographics_payload(payload)
    unexpected = sorted(set(payload) - SELF_SERVICE_DEMOGRAPHICS_FIELDS)
    if unexpected:
        raise HTTPException(
            status_code=403,
            detail="Unsupported self-service demographic fields: " + ", ".join(unexpected),
        )
    if not payload:
        raise HTTPException(status_code=422, detail="At least one demographic field is required")

    employee = resolve_employee(current_user, db, None)
    actor = actor_id(current_user)
    if employee.user_id is None or str(employee.user_id) != str(actor):
        raise HTTPException(status_code=403, detail="Not allowed to update this profile")

    status = payload.get("maritalStatus", employee.marital_status)
    marriage = (
        payload["marriageDate"] if "marriageDate" in payload else employee.marriage_date
    )
    if status == "Married" and marriage is None:
        raise HTTPException(
            status_code=422,
            detail="marriageDate is required when marital status is Married",
        )

    changed: list[str] = []
    for key, value in payload.items():
        track(employee, DEMOGRAPHICS_COLUMN[key], value, changed)
    if status != "Married":
        track(employee, "marriage_date", None, changed)
        if "spouseName" not in payload:
            track(employee, "spouse_name", None, changed)
    finalize_update(employee, changed, actor, "employee", employee.job_code, db)
    return employee
