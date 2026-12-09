"""HR edits to another employee's profile (QA #23).

An active HR Admin or Super Admin may change another employee's contact
details (phone, personal email, addresses) and personal details (gender,
blood group, marital status, spouse name, marriage date). The same field
validation as employee self-service applies.

Legal name, date of birth and nationality stay locked on every path (name
changes go through the name-change request; see QA #5). Identity documents
and bank details are not editable here.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy.orm import Session

import security
from models.employeeDetails import nc_EmployeeDetails
from services.employee.self_service import (
    DEMOGRAPHICS_COLUMN,
    SELF_SERVICE_CONTACT_FIELDS,
    SELF_SERVICE_DEMOGRAPHICS_FIELDS,
    _active_contact,
    _copy_permanent,
    contact_payload_dict,
    demographics_payload_dict,
)
from services.personal_info import EMPLOYEE_RECORD_EDITORS, finalize_update, not_deleted, track

# Same rule as the REST profile endpoints (services/personal_info.py).
HR_EDITOR_LEVELS = EMPLOYEE_RECORD_EDITORS
EDITABLE_CONTACT_FIELDS = SELF_SERVICE_CONTACT_FIELDS
EDITABLE_PERSONAL_FIELDS = SELF_SERVICE_DEMOGRAPHICS_FIELDS


def require_hr_editor(current_user: dict, db: Session):
    """Return the active HR Admin or Super Admin making the change."""
    actor = security.require_roles(current_user, db, HR_EDITOR_LEVELS)
    if not security.account_is_active(actor):
        raise HTTPException(status_code=403, detail="Access denied")
    return actor


def employee_by_job_code(db: Session, job_code) -> nc_EmployeeDetails:
    try:
        code = job_code if isinstance(job_code, uuid.UUID) else uuid.UUID(str(job_code))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Employee profile not found") from exc
    employee = (
        db.query(nc_EmployeeDetails)
        .filter(nc_EmployeeDetails.job_code == code, not_deleted(nc_EmployeeDetails.deleted))
        .first()
    )
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee profile not found")
    return employee


def split_changes(changes: dict) -> tuple[dict, dict]:
    """Split one change set into contact and personal parts; refuse anything else."""
    unknown = sorted(set(changes) - EDITABLE_CONTACT_FIELDS - EDITABLE_PERSONAL_FIELDS)
    if unknown:
        raise HTTPException(
            status_code=403,
            detail="These fields cannot be changed here: " + ", ".join(unknown),
        )
    contact = {k: v for k, v in changes.items() if k in EDITABLE_CONTACT_FIELDS}
    personal = {k: v for k, v in changes.items() if k in EDITABLE_PERSONAL_FIELDS}
    if not contact and not personal:
        raise HTTPException(status_code=422, detail="At least one field to change is required")
    return contact, personal


def hr_update_employee(db: Session, *, actor_user_id, job_code, changes: dict) -> dict:
    """Apply one validated HR change set to another employee. Does not commit."""
    actor = require_hr_editor({"member_id": str(actor_user_id)}, db)
    employee = employee_by_job_code(db, job_code)
    contact, personal = split_changes(changes)
    result = {"employee_name": employee.full_name, "job_code": employee.job_code, "changed": []}

    if contact:
        from services.employee.ai_payload_validation import validated_contact_payload

        payload = validated_contact_payload(contact)
        row = _active_contact(db, employee.job_code)
        if row is None:
            raise HTTPException(status_code=404, detail="contact details do not exist")
        changed: list[str] = []
        for column, value in payload.items():
            if column == "same_as_current":
                continue
            track(row, column, value, changed)
        if payload.get("same_as_current"):
            _copy_permanent(row, changed)
        finalize_update(row, changed, actor.user_id, "contact", row.tid, db)
        result["changed"].extend(changed)
        result["contact"] = contact_payload_dict(row)

    if personal:
        from services.employee.ai_payload_validation import validated_demographics_payload

        payload = validated_demographics_payload(personal)
        status = payload.get("maritalStatus", employee.marital_status)
        marriage = payload["marriageDate"] if "marriageDate" in payload else employee.marriage_date
        if status == "Married" and marriage is None:
            raise HTTPException(
                status_code=422, detail="marriageDate is required when marital status is Married"
            )
        changed = []
        for key, value in payload.items():
            track(employee, DEMOGRAPHICS_COLUMN[key], value, changed)
        if status != "Married":
            track(employee, "marriage_date", None, changed)
            if "spouseName" not in payload:
                track(employee, "spouse_name", None, changed)
        finalize_update(employee, changed, actor.user_id, "employee", employee.job_code, db)
        result["changed"].extend(changed)
        result["personal"] = demographics_payload_dict(employee)
    db.flush()
    return result
