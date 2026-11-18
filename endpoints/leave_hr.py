"""HR leave routes.

Every operation passes the authenticated member to a service that locks and
rechecks an active reviewer row. ``accessLevel`` is not read. The client
does not send actor kind, submission time, or cancellation ``as_of``.
"""

import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

import security
from database import get_db
from endpoints.leave_http import actor_id, invoke
from schemas.leave_hr import (
    AdjustmentBody,
    AdjustmentResponse,
    BalanceReportResponse,
    EmploymentDatesBody,
    EmploymentResponse,
    ExceptionBody,
    HolidayBody,
    HolidayCorrectionBody,
    HolidayResponse,
    JoiningDateBody,
    LedgerReportResponse,
    OpenPolicyBody,
    PolicyPatchBody,
    PolicyResponse,
    RequestReportResponse,
    ReverseBody,
    ReviewerCreateBody,
    ReviewerResponse,
)
from schemas.leave_requests import (
    CancelLeaveBody,
    CancellationResponse,
    DecisionBody,
    DecisionResponse,
    SubmittedRequestResponse,
)
from services.leave.adjustment_service import adjust_balance
from services.leave.decision_service import decide, reverse_approval
from services.leave.policy_service import (
    add_holiday,
    add_hr_reviewer,
    correct_holiday,
    deactivate_hr_reviewer,
    list_current_holidays,
    list_hr_reviewers,
    open_next_policy,
    reactivate_hr_reviewer,
    set_employment_dates,
    set_joining_date,
    update_current_policy,
)
from services.leave.report_service import (
    balance_report,
    balance_report_csv,
    ledger_report,
    ledger_report_csv,
    request_report,
    request_report_csv,
)
from services.leave.request_service import cancel_hr, submit_hr_exception

router = APIRouter()


@router.get("/leaves/hr-reviewers", response_model=list[ReviewerResponse])
def get_hr_reviewers(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(invoke(db, lambda: list_hr_reviewers(db, actor_user_id=member_id)))


@router.post("/leaves/hr-reviewers", response_model=ReviewerResponse)
def create_hr_reviewer(
    body: ReviewerCreateBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: add_hr_reviewer(
            db, actor_user_id=member_id, user_id=body.user_id
        ),
    )


@router.post(
    "/leaves/hr-reviewers/{user_id}/deactivate",
    response_model=ReviewerResponse,
)
def deactivate_reviewer(
    user_id: uuid.UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: deactivate_hr_reviewer(
            db, actor_user_id=member_id, user_id=user_id
        ),
    )


@router.post(
    "/leaves/hr-reviewers/{user_id}/reactivate",
    response_model=ReviewerResponse,
)
def reactivate_reviewer(
    user_id: uuid.UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: reactivate_hr_reviewer(
            db, actor_user_id=member_id, user_id=user_id
        ),
    )


@router.post("/leaves/requests/exceptions", response_model=SubmittedRequestResponse)
def create_leave_exception(
    body: ExceptionBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: submit_hr_exception(
            db,
            reviewer_user_id=member_id,
            job_code=body.job_code,
            type_code=body.type_code,
            start_date=body.start_date,
            end_date=body.end_date,
            portion=body.portion,
            hr_exception_reason=body.hr_exception_reason,
            reason=body.reason,
        ),
    )


@router.post(
    "/leaves/requests/{leave_request_code}/hr-decision",
    response_model=DecisionResponse,
)
def decide_leave_as_hr(
    leave_request_code: uuid.UUID,
    body: DecisionBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: decide(
            db,
            leave_request_code=leave_request_code,
            actor_user_id=member_id,
            actor_kind="hr",
            decision=body.decision,
            comment=body.comment,
            reason=body.reason,
        ),
    )


@router.post(
    "/leaves/requests/{leave_request_code}/hr-reverse",
    response_model=DecisionResponse,
)
def reverse_leave_approval(
    leave_request_code: uuid.UUID,
    body: ReverseBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: reverse_approval(
            db,
            leave_request_code=leave_request_code,
            actor_user_id=member_id,
            reason=body.reason,
        ),
    )


@router.post(
    "/leaves/requests/{leave_request_code}/hr-cancellations",
    response_model=CancellationResponse,
)
def cancel_leave_as_hr(
    leave_request_code: uuid.UUID,
    body: CancelLeaveBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: cancel_hr(
            db,
            leave_request_code=leave_request_code,
            actor_user_id=member_id,
            session_ids=body.session_ids,
            reason=body.reason,
        ),
    )


@router.post("/leaves/policy-versions", response_model=PolicyResponse)
def open_policy_version(
    body: OpenPolicyBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: open_next_policy(
            db,
            actor_user_id=member_id,
            effective_from=body.effective_from,
            entitlements=dict(body.entitlements),
            saturday_is_weekend=body.saturday_is_weekend,
            sunday_is_weekend=body.sunday_is_weekend,
            retroactive_window_days=body.retroactive_window_days,
            expiry_notice_lead_days=body.expiry_notice_lead_days,
            approval_reminder_after_days=body.approval_reminder_after_days,
            outbox_max_attempts=body.outbox_max_attempts,
            outbox_backoff_seconds=body.outbox_backoff_seconds,
        ),
    )


@router.patch("/leaves/policy/current", response_model=PolicyResponse)
def patch_current_policy(
    body: PolicyPatchBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: update_current_policy(
            db, actor_user_id=member_id, changes=body.changes()
        ),
    )


@router.get("/leaves/holidays", response_model=list[HolidayResponse])
def get_holidays(
    year: int = Query(),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(
        invoke(
            db,
            lambda: list_current_holidays(db, actor_user_id=member_id, year=year),
        )
    )


@router.post("/leaves/holidays", response_model=HolidayResponse)
def create_holiday(
    body: HolidayBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: add_holiday(
            db,
            actor_user_id=member_id,
            holiday_date=body.holiday_date,
            holiday_name=body.holiday_name,
        ),
    )


@router.post(
    "/leaves/holidays/{holiday_id}/corrections",
    response_model=HolidayResponse,
)
def correct_one_holiday(
    holiday_id: uuid.UUID,
    body: HolidayCorrectionBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: correct_holiday(
            db,
            actor_user_id=member_id,
            holiday_id=holiday_id,
            holiday_date=body.holiday_date,
            holiday_name=body.holiday_name,
            correction_reason=body.correction_reason,
        ),
    )


@router.post(
    "/leaves/employees/{job_code}/joining-date",
    response_model=EmploymentResponse,
)
def set_employee_joining_date(
    job_code: uuid.UUID,
    body: JoiningDateBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: set_joining_date(
            db,
            actor_user_id=member_id,
            job_code=job_code,
            date_of_joining=body.date_of_joining,
        ),
    )


@router.post(
    "/leaves/employees/{job_code}/employment-dates",
    response_model=EmploymentResponse,
)
def set_employee_employment_dates(
    job_code: uuid.UUID,
    body: EmploymentDatesBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    supplied = body.supplied()
    return invoke(
        db,
        lambda: set_employment_dates(
            db,
            actor_user_id=member_id,
            job_code=job_code,
            **supplied,
        ),
    )


@router.post("/leaves/adjustments", response_model=AdjustmentResponse)
def create_adjustment(
    body: AdjustmentBody,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return invoke(
        db,
        lambda: adjust_balance(
            db,
            actor_user_id=member_id,
            job_code=body.job_code,
            type_code=body.type_code,
            leave_year=body.leave_year,
            quantity=body.quantity,
            reason=body.reason,
            token=body.token,
            leave_balance_bucket_id=body.leave_balance_bucket_id,
            credit_date=body.credit_date,
        ),
    )


@router.get("/leaves/reports/balances", response_model=list[BalanceReportResponse])
def get_balance_report(
    leave_year: int = Query(),
    type_code: str | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(
        invoke(
            db,
            lambda: balance_report(
                db,
                actor_user_id=member_id,
                leave_year=leave_year,
                type_code=type_code,
            ),
        )
    )


@router.get("/leaves/reports/requests", response_model=list[RequestReportResponse])
def get_request_report(
    leave_year: int = Query(),
    status: str | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(
        invoke(
            db,
            lambda: request_report(
                db,
                actor_user_id=member_id,
                leave_year=leave_year,
                status=status,
            ),
        )
    )


@router.get("/leaves/reports/ledger", response_model=list[LedgerReportResponse])
def get_ledger_report(
    job_code: uuid.UUID = Query(),
    leave_year: int = Query(),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    return list(
        invoke(
            db,
            lambda: ledger_report(
                db,
                actor_user_id=member_id,
                job_code=job_code,
                leave_year=leave_year,
            ),
        )
    )


@router.get("/leaves/reports/balances.csv")
def get_balance_report_csv(
    leave_year: int = Query(),
    type_code: str | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    content = invoke(
        db,
        lambda: balance_report_csv(
            db,
            actor_user_id=member_id,
            leave_year=leave_year,
            type_code=type_code,
        ),
    )
    return Response(content=content, media_type="text/csv")


@router.get("/leaves/reports/requests.csv")
def get_request_report_csv(
    leave_year: int = Query(),
    status: str | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    content = invoke(
        db,
        lambda: request_report_csv(
            db,
            actor_user_id=member_id,
            leave_year=leave_year,
            status=status,
        ),
    )
    return Response(content=content, media_type="text/csv")


@router.get("/leaves/reports/ledger.csv")
def get_ledger_report_csv(
    job_code: uuid.UUID = Query(),
    leave_year: int = Query(),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    member_id = actor_id(current_user)
    content = invoke(
        db,
        lambda: ledger_report_csv(
            db,
            actor_user_id=member_id,
            job_code=job_code,
            leave_year=leave_year,
        ),
    )
    return Response(content=content, media_type="text/csv")
