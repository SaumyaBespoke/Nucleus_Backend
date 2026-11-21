from datetime import date
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from models.education import nc_Education
from schemas.education import EducationCreate, EducationListResponse, EducationUpdate, EducationWriteResponse
from services.employee.verification import evidence_verification_status
from services.personal_info import (
    actor_id,
    finalize_update,
    not_deleted,
    owned_document,
    owned_row,
    resolve_employee,
    track,
)

router = APIRouter()


def _check(start_year: int, end_year: Optional[int], score, score_type) -> None:
    current_year = date.today().year
    for value in (start_year, end_year):
        if value is not None and (value < 1950 or value > current_year + 6):
            raise HTTPException(status_code=422, detail="year is out of range")
    if end_year is not None and end_year < start_year:
        raise HTTPException(status_code=422, detail="end_year cannot be before start_year")
    if (score is None) != (score_type is None):
        raise HTTPException(status_code=422, detail="score and score_type must be provided together")


def _data(row: nc_Education) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "institution": row.institution,
        "degree": row.degree,
        "specialization": row.specialization,
        "start_year": row.start_year,
        "end_year": row.end_year,
        "score": row.score,
        "score_type": row.score_type,
        "document_id": str(row.document_id) if row.document_id else None,
        "verification_status": evidence_verification_status(row.document_id),
    }


@router.post("/addEducation", response_model=EducationWriteResponse)
def addEducation(
    payload: EducationCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        if payload.document_id is not None:
            owned_document(db, employee, payload.document_id, "EDUCATION")
        created = nc_Education(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            institution=payload.institution,
            degree=payload.degree,
            specialization=payload.specialization,
            start_year=payload.start_year,
            end_year=payload.end_year,
            score=payload.score,
            score_type=payload.score_type,
            document_id=payload.document_id,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Education added successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error adding education: {exc}")


@router.get("/getEducation", response_model=EducationListResponse)
def getEducation(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        rows = (
            db.query(nc_Education)
            .filter(nc_Education.job_code == employee.job_code, not_deleted(nc_Education.deleted))
            .all()
        )
        return {
            "status": "success",
            "message": "Education fetched successfully",
            "education": [_data(row) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching education: {exc}")


@router.put("/updateEducation", response_model=EducationWriteResponse)
def updateEducation(
    payload: EducationUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_Education, payload.tid, employee, "Education record")
        provided = payload.model_dump(exclude_unset=True)
        provided.pop("tid", None)
        start_year = provided.get("start_year", current.start_year)
        end_year = provided["end_year"] if "end_year" in provided else current.end_year
        score = provided["score"] if "score" in provided else current.score
        score_type = provided["score_type"] if "score_type" in provided else current.score_type
        _check(start_year, end_year, score, score_type)
        if "document_id" in provided and provided["document_id"] is not None:
            owned_document(db, employee, provided["document_id"], "EDUCATION")
        changed = []
        for field, value in provided.items():
            track(current, field, value, changed)
        finalize_update(current, changed, actor_id(current_user), "education", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Education updated successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating education: {exc}")


@router.delete("/education", response_model=EducationWriteResponse)
def deleteEducation(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_Education, tid, employee, "Education record")
        changed = []
        track(current, "deleted", True, changed)
        finalize_update(current, changed, actor_id(current_user), "education", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Education deleted successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting education: {exc}")
