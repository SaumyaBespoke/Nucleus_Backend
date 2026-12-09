from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from error_handling import internal_error
from database import get_db
from models.contactinfo import nc_ContactDetails
from schemas.contactinfo import ContactCreate, ContactResponse, ContactUpdate
from services.personal_info import (
    ADDRESS_FIELDS,
    actor_id,
    addresses_match,
    finalize_update,
    not_deleted,
    resolve_employee,
    track,
)

router = APIRouter()

CONTACT_COLUMNS = (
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
    "preferred_communication_language",
)


def _active_contact(db: Session, job_code):
    return (
        db.query(nc_ContactDetails)
        .filter(nc_ContactDetails.job_code == job_code, not_deleted(nc_ContactDetails.deleted))
        .first()
    )


def _contact_data(row: nc_ContactDetails) -> dict:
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


def _copy_permanent(row: nc_ContactDetails, changed: list) -> None:
    for field in ADDRESS_FIELDS:
        track(row, f"permanent_{field}", getattr(row, f"current_{field}"), changed)


@router.post("/addcontactInfo", response_model=ContactResponse)
def addcontactInfo(
    postcontactDetails: ContactCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        if _active_contact(db, employee.job_code):
            raise HTTPException(status_code=409, detail="contact details already exist")

        values = postcontactDetails.model_dump()
        created = nc_ContactDetails(
            job_code=employee.job_code,
            employee_code=employee.employee_code,
            created_by=actor_id(current_user),
            deleted=False,
            **{column: values.get(column) for column in CONTACT_COLUMNS},
        )
        if postcontactDetails.same_as_current:
            _copy_permanent(created, [])
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Member contact details added successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
            "contactInfo": _contact_data(created),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error adding contact information", exc) from exc


@router.put("/updatecontactInfo", response_model=ContactResponse)
def updatecontactInfo(
    postcontactDetails: ContactUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = _active_contact(db, employee.job_code)
        if current is None:
            raise HTTPException(status_code=404, detail="contact details do not exist")

        provided = postcontactDetails.model_dump(exclude_unset=True)
        # Employees updating their own contact must use PUT /me/contact so
        # field-level self-service rules are enforced in one place.
        if employee_code is None and str(employee.user_id) == str(
            actor_id(current_user)
        ):
            raise HTTPException(
                status_code=403,
                detail="Use PUT /api/1.0/me/contact for employee self-service contact updates",
            )
        changed = []
        for column in CONTACT_COLUMNS:
            if column in provided:
                track(current, column, provided[column], changed)
        if provided.get("same_as_current"):
            _copy_permanent(current, changed)
        finalize_update(current, changed, actor_id(current_user), "contact", current.tid, db)
        db.commit()
        db.refresh(current)
        return {
            "status": "success",
            "message": "Member contact details updated successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
            "contactInfo": _contact_data(current),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error updating contact information", exc) from exc


@router.get("/getcontactInfo", response_model=ContactResponse)
def getcontactInfo(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = _active_contact(db, employee.job_code)
        # An employee who has not saved contact details yet gets contactInfo: null (200), not a
        # 404: the profile page treats it as empty. A missing employee is still 404.
        return {
            "status": "success",
            "message": "Contact information fetched successfully" if current else "No contact information saved yet",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
            "contactInfo": _contact_data(current) if current is not None else None,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise internal_error("Error fetching contact information", exc) from exc
