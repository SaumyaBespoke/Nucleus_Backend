from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from models.familyDetails import nc_FamilyDetails
from models.nominee import nc_Nominee
from schemas.familyDetails import (
    FamilyCreate,
    FamilyListResponse,
    FamilyUpdate,
    FamilyWriteResponse,
)
from services.personal_info import (
    actor_id,
    finalize_update,
    iso,
    not_deleted,
    owned_row,
    resolve_employee,
    track,
)

router = APIRouter()

FAMILY_FIELDS = (
    "full_name",
    "relation_type",
    "dob",
    "gender",
    "dependent",
    "phone",
    "occupation",
    "address",
)


def _family_data(row: nc_FamilyDetails) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "full_name": row.full_name,
        "relation_type": row.relation_type,
        "dob": iso(row.dob),
        "gender": row.gender,
        "dependent": bool(row.dependent),
        "phone": row.phone,
        "occupation": row.occupation,
        "address": row.address,
    }


@router.post("/addFamilyDetails", response_model=FamilyWriteResponse)
def addFamilyDetails(
    familyDetails: FamilyCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        created = nc_FamilyDetails(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            full_name=familyDetails.full_name,
            relation_type=familyDetails.relation_type,
            dob=familyDetails.dob,
            gender=familyDetails.gender,
            dependent=familyDetails.dependent,
            phone=familyDetails.phone,
            occupation=familyDetails.occupation,
            address=familyDetails.address,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Member family details added successfully",
            "member_id": str(current_user["member_id"]),
            "familyDetails_ID": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error adding family details: {exc}")


@router.get("/getFamilyDetails", response_model=FamilyListResponse)
def getFamilyDetails(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        rows = (
            db.query(nc_FamilyDetails)
            .filter(nc_FamilyDetails.job_code == employee.job_code, not_deleted(nc_FamilyDetails.deleted))
            .all()
        )
        return {
            "status": "success",
            "message": "Family details fetched successfully",
            "familyDetails": [_family_data(row) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching family details: {exc}")


@router.put("/updateFamilyDetails", response_model=FamilyWriteResponse)
def updateFamilyDetails(
    familyDetails: FamilyUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_FamilyDetails, familyDetails.tid, employee, "Family record")
        provided = familyDetails.model_dump(exclude_unset=True)
        provided.pop("tid", None)
        changed = []
        for field in FAMILY_FIELDS:
            if field in provided:
                track(current, field, provided[field], changed)
        finalize_update(current, changed, actor_id(current_user), "family", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Member family details updated successfully",
            "member_id": str(current_user["member_id"]),
            "fd_id": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating family details: {exc}")


@router.delete("/familyDetails", response_model=FamilyWriteResponse)
def deleteFamilyDetails(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_FamilyDetails, tid, employee, "Family record")
        nominee = (
            db.query(nc_Nominee)
            .filter(nc_Nominee.family_tid == current.tid, not_deleted(nc_Nominee.deleted))
            .first()
        )
        if nominee is not None:
            raise HTTPException(status_code=409, detail="Remove nominees before deleting this family member")
        changed = []
        track(current, "deleted", True, changed)
        finalize_update(current, changed, actor_id(current_user), "family", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Family record deleted successfully",
            "member_id": str(current_user["member_id"]),
            "fd_id": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting family details: {exc}")
