from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from models.previousEmployment import nc_PreviousEmployment
from schemas.previousEmployment import (
    ExperienceCreate,
    ExperienceListResponse,
    ExperienceUpdate,
    ExperienceWriteResponse,
)
from services.employee.verification import evidence_verification_status
from services.personal_info import (
    actor_id,
    finalize_update,
    iso,
    not_deleted,
    owned_document,
    owned_row,
    resolve_employee,
    track,
)

router = APIRouter()


def _check(start_date, end_date, currently_working: bool) -> None:
    if currently_working and end_date is not None:
        raise HTTPException(status_code=422, detail="end_date must be empty when currently_working is true")
    if not currently_working and end_date is None:
        raise HTTPException(status_code=422, detail="end_date is required unless currently_working is true")
    if end_date is not None and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date cannot be before start_date")


def _data(row: nc_PreviousEmployment) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "employer": row.employer,
        "designation": row.designation,
        "start_date": iso(row.start_date),
        "end_date": iso(row.end_date),
        "currently_working": bool(row.currently_working),
        "location": row.location,
        "document_id": str(row.document_id) if row.document_id else None,
        "verification_status": evidence_verification_status(row.document_id),
    }


@router.post("/addPreviousEmployment", response_model=ExperienceWriteResponse)
def addPreviousEmployment(
    payload: ExperienceCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        if payload.document_id is not None:
            owned_document(db, employee, payload.document_id, "EXPERIENCE")
        created = nc_PreviousEmployment(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            employer=payload.employer,
            designation=payload.designation,
            start_date=payload.start_date,
            end_date=payload.end_date,
            currently_working=payload.currently_working,
            location=payload.location,
            document_id=payload.document_id,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Previous employment added successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error adding previous employment: {exc}")


@router.get("/getPreviousEmployment", response_model=ExperienceListResponse)
def getPreviousEmployment(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        rows = (
            db.query(nc_PreviousEmployment)
            .filter(
                nc_PreviousEmployment.job_code == employee.job_code,
                not_deleted(nc_PreviousEmployment.deleted),
            )
            .all()
        )
        return {
            "status": "success",
            "message": "Previous employment fetched successfully",
            "previousEmployment": [_data(row) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching previous employment: {exc}")


@router.put("/updatePreviousEmployment", response_model=ExperienceWriteResponse)
def updatePreviousEmployment(
    payload: ExperienceUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_PreviousEmployment, payload.tid, employee, "Employment record")
        provided = payload.model_dump(exclude_unset=True)
        provided.pop("tid", None)
        currently = provided.get("currently_working", current.currently_working)
        end_date = provided["end_date"] if "end_date" in provided else current.end_date
        start_date = provided.get("start_date", current.start_date)
        if currently:
            end_date = None
            provided["end_date"] = None
        _check(start_date, end_date, currently)
        if "document_id" in provided and provided["document_id"] is not None:
            owned_document(db, employee, provided["document_id"], "EXPERIENCE")
        changed = []
        for field, value in provided.items():
            track(current, field, value, changed)
        finalize_update(current, changed, actor_id(current_user), "previous_employment", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Previous employment updated successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating previous employment: {exc}")


@router.delete("/previousEmployment", response_model=ExperienceWriteResponse)
def deletePreviousEmployment(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_PreviousEmployment, tid, employee, "Employment record")
        changed = []
        track(current, "deleted", True, changed)
        finalize_update(current, changed, actor_id(current_user), "previous_employment", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Previous employment deleted successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting previous employment: {exc}")
