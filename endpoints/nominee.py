from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from models.familyDetails import nc_FamilyDetails
from models.nominee import nc_Nominee
from schemas.nominee import NomineeCreate, NomineeListResponse, NomineeUpdate, NomineeWriteResponse
from services.personal_info import (
    actor_id,
    assert_guardian,
    assert_nominee_share,
    finalize_update,
    not_deleted,
    owned_row,
    resolve_employee,
    track,
)

router = APIRouter()


def _shares(db: Session, job_code, scheme: str, exclude: UUID | None = None) -> list[int]:
    query = db.query(nc_Nominee).filter(
        nc_Nominee.job_code == job_code,
        nc_Nominee.scheme == scheme,
        not_deleted(nc_Nominee.deleted),
    )
    rows = query.all()
    if exclude is None:
        return [row.share_percent for row in rows]
    return [row.share_percent for row in rows if row.tid != exclude]


def _duplicate(db: Session, job_code, family_tid, scheme: str, exclude: UUID | None = None):
    rows = (
        db.query(nc_Nominee)
        .filter(
            nc_Nominee.job_code == job_code,
            nc_Nominee.family_tid == family_tid,
            nc_Nominee.scheme == scheme,
            not_deleted(nc_Nominee.deleted),
        )
        .all()
    )
    return next((row for row in rows if exclude is None or row.tid != exclude), None)


def _data(row: nc_Nominee) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "family_tid": str(row.family_tid),
        "scheme": row.scheme,
        "share_percent": row.share_percent,
        "guardian_name": row.guardian_name,
    }


@router.post("/addNominee", response_model=NomineeWriteResponse)
def addNominee(
    payload: NomineeCreate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        family = owned_row(db, nc_FamilyDetails, payload.family_tid, employee, "Family record")
        if _duplicate(db, employee.job_code, family.tid, payload.scheme):
            raise HTTPException(status_code=409, detail="This family member is already a nominee for the scheme")
        assert_nominee_share(_shares(db, employee.job_code, payload.scheme), payload.share_percent)
        assert_guardian(family.dob, payload.guardian_name)
        created = nc_Nominee(
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            family_tid=family.tid,
            scheme=payload.scheme,
            share_percent=payload.share_percent,
            guardian_name=payload.guardian_name,
            created_by=actor_id(current_user),
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Nominee added successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(created.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error adding nominee: {exc}")


@router.get("/getNominees", response_model=NomineeListResponse)
def getNominees(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        rows = (
            db.query(nc_Nominee)
            .filter(nc_Nominee.job_code == employee.job_code, not_deleted(nc_Nominee.deleted))
            .all()
        )
        return {
            "status": "success",
            "message": "Nominees fetched successfully",
            "nominees": [_data(row) for row in rows],
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error fetching nominees: {exc}")


@router.put("/updateNominee", response_model=NomineeWriteResponse)
def updateNominee(
    payload: NomineeUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_Nominee, payload.tid, employee, "Nominee")
        provided = payload.model_dump(exclude_unset=True)
        family_tid = provided.get("family_tid", current.family_tid)
        family = owned_row(db, nc_FamilyDetails, family_tid, employee, "Family record")
        scheme = provided.get("scheme", current.scheme)
        share = provided.get("share_percent", current.share_percent)
        guardian = provided["guardian_name"] if "guardian_name" in provided else current.guardian_name
        if _duplicate(db, employee.job_code, family.tid, scheme, exclude=current.tid):
            raise HTTPException(status_code=409, detail="This family member is already a nominee for the scheme")
        assert_nominee_share(_shares(db, employee.job_code, scheme, exclude=current.tid), share)
        assert_guardian(family.dob, guardian)
        changed = []
        for field, value in provided.items():
            if field != "tid":
                track(current, field, value, changed)
        finalize_update(current, changed, actor_id(current_user), "nominee", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Nominee updated successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating nominee: {exc}")


@router.delete("/nominee", response_model=NomineeWriteResponse)
def deleteNominee(
    tid: UUID = Query(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = owned_row(db, nc_Nominee, tid, employee, "Nominee")
        changed = []
        track(current, "deleted", True, changed)
        finalize_update(current, changed, actor_id(current_user), "nominee", current.tid, db)
        db.commit()
        return {
            "status": "success",
            "message": "Nominee deleted successfully",
            "member_id": str(current_user["member_id"]),
            "tid": str(current.tid),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting nominee: {exc}")
