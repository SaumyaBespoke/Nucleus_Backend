"""Manager routes for direct reports' leave.

The manager is always the token user. Who counts as a report, and what the
manager may do, is decided in ``services.leave.team_service``.
"""

import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

import security
from database import get_db
from endpoints.leave_http import actor_id, invoke
from schemas.leave_requests import (
    BalanceResponse,
    CancelLeaveBody,
    CancellationResponse,
    HistoryItemResponse,
    LeaveTypeCode,
    Portion,
    SubmittedRequestResponse,
)
from services.leave.team_service import apply_for_report, cancel_for_report, list_team

router = APIRouter()


class TeamMemberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    job_code: uuid.UUID
    name: str
    email: str | None
    balances: list[BalanceResponse]
    requests: list[HistoryItemResponse]


class TeamApplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_user_id: uuid.UUID
    type_code: LeaveTypeCode
    start_date: date
    end_date: date
    portion: Portion
    reason: str | None = None


@router.get("/leaves/team", response_model=list[TeamMemberResponse])
def my_team_leave(
    leave_year: int | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Balances and requests for each of the caller's direct reports."""
    member_id = actor_id(current_user)
    return list(invoke(db, lambda: list_team(db, manager_user_id=member_id, leave_year=leave_year)))


@router.post("/leaves/team/requests", response_model=SubmittedRequestResponse)
def apply_leave_for_report(
    body: TeamApplyBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Apply leave for a direct report; it is approved by the caller at once."""
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: apply_for_report(
            db,
            manager_user_id=member_id,
            employee_user_id=body.employee_user_id,
            type_code=body.type_code,
            start_date=body.start_date,
            end_date=body.end_date,
            portion=body.portion,
            reason=body.reason,
        ),
    )


@router.post(
    "/leaves/team/requests/{leave_request_code}/cancellations",
    response_model=CancellationResponse,
)
def cancel_leave_for_report(
    leave_request_code: uuid.UUID,
    body: CancelLeaveBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: cancel_for_report(
            db,
            manager_user_id=member_id,
            leave_request_code=leave_request_code,
            session_ids=body.session_ids,
            reason=body.reason,
        ),
    )
