from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from error_handling import internal_error
from database import get_db
from models.identificationDetails import nc_Identification
from schemas.identification import (
    IdentificationCreate,
    IdentificationListResponse,
    IdentificationUpdate,
    IdentificationWriteResponse,
)
from schemas.lookups import normalize_id
from services.personal_info import (
    actor_id,
    assign_secret,
    encrypt_secret,
    finalize_update,
    identification_to_dict,
    not_deleted,
    owned_row,
    require_expiry,
    require_editor_for_other,
    resolve_employee,
    track,
)

router = APIRouter()


def _normalize_or_422(id_type: str, id_number: str) -> str:
    try:
        return normalize_id(id_type, id_number)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _store_number(id_type: str, id_number: str) -> str:
    if id_type == "AADHAAR":
        return encrypt_secret(id_number)
    return id_number


@router.post("/addIdentification", response_model=IdentificationWriteResponse)
def addIdentification(
    payload: IdentificationCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        require_editor_for_other(current_user, db, employee, "government ID details")
        existing = (
            db.query(nc_Identification)
            .filter(
                nc_Identification.job_code == employee.job_code,
                nc_Identification.id_type == payload.id_type,
                not_deleted(nc_Identification.deleted),
            )
            .first()
        )
        if existing:
            raise HTTPException(status_code=409, detail="An active record for this id type already exists")
        created = nc_Identification(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            id_type=payload.id_type,
            id_number=_store_number(payload.id_type, payload.id_number),
            issue_date=payload.issue_date,
            expiry_date=payload.expiry_date,
            issuing_authority=payload.issuing_authority,
            id_proof_flag=False,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Identification added successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error adding identification", exc) from exc


@router.get("/getIdentification", response_model=IdentificationListResponse)
def getIdentification(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        rows = (
            db.query(nc_Identification)
            .filter(nc_Identification.job_code == employee.job_code, not_deleted(nc_Identification.deleted))
            .all()
        )
        return {
            "status": "success",
            "message": "Identification fetched successfully",
            "identification": [identification_to_dict(row) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise internal_error("Error fetching identification", exc) from exc


@router.put("/updateIdentification", response_model=IdentificationWriteResponse)
def updateIdentification(
    payload: IdentificationUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        require_editor_for_other(current_user, db, employee, "government ID details")
        current = owned_row(db, nc_Identification, payload.tid, employee, "Identification record")
        provided = payload.model_dump(exclude_unset=True)
        expiry = provided["expiry_date"] if "expiry_date" in provided else current.expiry_date
        require_expiry(current.id_type, expiry)
        changed = []
        if "id_number" in provided:
            number = _normalize_or_422(current.id_type, provided.pop("id_number"))
            if current.id_type == "AADHAAR":
                if assign_secret(current, "id_number", number):
                    changed.append("id_number")
            else:
                track(current, "id_number", number, changed)
        for field in ("issue_date", "expiry_date", "issuing_authority"):
            if field in provided:
                track(current, field, provided[field], changed)
        finalize_update(current, changed, actor_id(current_user), "identification", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Identification updated successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error updating identification", exc) from exc


@router.delete("/identification", response_model=IdentificationWriteResponse)
def deleteIdentification(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        require_editor_for_other(current_user, db, employee, "government ID details")
        current = owned_row(db, nc_Identification, tid, employee, "Identification record")
        changed = []
        track(current, "deleted", True, changed)
        finalize_update(current, changed, actor_id(current_user), "identification", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Identification deleted successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error deleting identification", exc) from exc
