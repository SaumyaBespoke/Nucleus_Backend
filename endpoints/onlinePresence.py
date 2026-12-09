from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from error_handling import internal_error
from database import get_db
from models.onlinePresence import nc_OnlinePresence
from schemas.onlinePresence import OnlinePresenceResponse, OnlinePresenceWrite
from services.personal_info import actor_id, finalize_update, not_deleted, resolve_employee, track

router = APIRouter()

URL_FIELDS = ("linkedin_url", "github_url", "portfolio_url", "blog_url")


def _active(db: Session, job_code):
    return (
        db.query(nc_OnlinePresence)
        .filter(nc_OnlinePresence.job_code == job_code, not_deleted(nc_OnlinePresence.deleted))
        .first()
    )


def _data(row: nc_OnlinePresence) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "linkedin_url": row.linkedin_url,
        "github_url": row.github_url,
        "portfolio_url": row.portfolio_url,
        "blog_url": row.blog_url,
    }


@router.put("/onlinePresence", response_model=OnlinePresenceResponse)
def upsertOnlinePresence(
    payload: OnlinePresenceWrite,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        provided = payload.model_dump(exclude_unset=True)
        current = _active(db, employee.job_code)
        if current is None:
            current = nc_OnlinePresence(
                employee_code=employee.employee_code,
                job_code=employee.job_code,
                created_by=actor_id(current_user),
                deleted=False,
                **{field: provided.get(field) for field in URL_FIELDS},
            )
            db.add(current)
        else:
            changed = []
            for field in URL_FIELDS:
                if field in provided:
                    track(current, field, provided[field], changed)
            finalize_update(current, changed, actor_id(current_user), "online_presence", current.tid, db)
        db.commit()
        db.refresh(current)
        return {
            "status": "success",
            "message": "Online presence saved successfully",
            "onlinePresence": _data(current),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise internal_error("Error saving online presence", exc) from exc


@router.get("/onlinePresence", response_model=OnlinePresenceResponse)
def getOnlinePresence(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        current = _active(db, employee.job_code)
        return {
            "status": "success",
            "message": "Online presence fetched successfully",
            "onlinePresence": _data(current) if current else None,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise internal_error("Error fetching online presence", exc) from exc
