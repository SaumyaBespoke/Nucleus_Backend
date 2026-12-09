from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from error_handling import internal_error
from database import get_db
from schemas.profileCompleteness import ProfileCompletenessResponse
from services.personal_info import profile_completeness, resolve_employee

router = APIRouter()


@router.get("/profileCompleteness", response_model=ProfileCompletenessResponse)
def getProfileCompleteness(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        return profile_completeness(db, employee)
    except HTTPException:
        raise
    except Exception as exc:
        raise internal_error("Error calculating profile completeness", exc) from exc
