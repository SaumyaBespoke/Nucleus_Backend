from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from models.emergencyContact import nc_EmergencyContact
from schemas.emergencyContact import EmergencyCreate, EmergencyListResponse, EmergencyUpdate, EmergencyWriteResponse
from services.personal_info import (
    actor_id,
    finalize_update,
    not_deleted,
    owned_row,
    resolve_employee,
    track,
)

router = APIRouter()


def _rows(db: Session, job_code):
    return (
        db.query(nc_EmergencyContact)
        .filter(nc_EmergencyContact.job_code == job_code, not_deleted(nc_EmergencyContact.deleted))
        .order_by(nc_EmergencyContact.crdate_time.asc())
        .all()
    )


def _data(row: nc_EmergencyContact) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "contact_name": row.contact_name,
        "relationship": row.relationship,
        "phone": row.phone,
        "is_primary": bool(row.is_primary),
    }


def _clear_primary(rows, except_row=None) -> None:
    for row in rows:
        if except_row is not None and row.tid == except_row.tid:
            continue
        row.is_primary = False


@router.post("/addEmergencyContact", response_model=EmergencyWriteResponse)
def addEmergencyContact(
    payload: EmergencyCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        existing = _rows(db, employee.job_code)
        make_primary = payload.is_primary or not existing
        if make_primary:
            _clear_primary(existing)
            db.flush()
        created = nc_EmergencyContact(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            contact_name=payload.contact_name,
            relationship=payload.relationship,
            phone=payload.phone,
            is_primary=make_primary,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Emergency contact added successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error adding emergency contact: {exc}")


@router.get("/getEmergencyContacts", response_model=EmergencyListResponse)
def getEmergencyContacts(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        return {
            "status": "success",
            "message": "Emergency contacts fetched successfully",
            "emergencyContacts": [_data(row) for row in _rows(db, employee.job_code)],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching emergency contacts: {exc}")


@router.put("/updateEmergencyContact", response_model=EmergencyWriteResponse)
def updateEmergencyContact(
    payload: EmergencyUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_EmergencyContact, payload.tid, employee, "Emergency contact")
        provided = payload.model_dump(exclude_unset=True)
        provided.pop("tid", None)
        if provided.get("is_primary") is True:
            _clear_primary(_rows(db, employee.job_code), except_row=current)
            db.flush()
        elif provided.get("is_primary") is False and current.is_primary:
            others = [row for row in _rows(db, employee.job_code) if row.tid != current.tid]
            if not others:
                provided.pop("is_primary")
        changed = []
        for field in ("contact_name", "relationship", "phone", "is_primary"):
            if field in provided:
                track(current, field, provided[field], changed)
        if provided.get("is_primary") is False:
            current.is_primary = False
            db.flush()
            others = [row for row in _rows(db, employee.job_code) if row.tid != current.tid]
            if others and not any(row.is_primary for row in others):
                others[0].is_primary = True
        finalize_update(current, changed, actor_id(current_user), "emergency_contact", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Emergency contact updated successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating emergency contact: {exc}")


@router.delete("/emergencyContact", response_model=EmergencyWriteResponse)
def deleteEmergencyContact(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_EmergencyContact, tid, employee, "Emergency contact")
        was_primary = bool(current.is_primary)
        changed = []
        track(current, "is_primary", False, changed)
        track(current, "deleted", True, changed)
        db.flush()
        if was_primary:
            remaining = _rows(db, employee.job_code)
            if remaining:
                remaining[0].is_primary = True
        finalize_update(current, changed, actor_id(current_user), "emergency_contact", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Emergency contact deleted successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting emergency contact: {exc}")
