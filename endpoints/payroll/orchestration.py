"""Employment Payslips orchestration (Super Admin and Payroll Admin).

GET  /orchestration/payroll                 live snapshot of one run
POST /orchestration/payroll/generate        create the month's run + generate PDFs
POST /orchestration/payroll/approve-and-send approve drafts, publish, email employees
"""

from datetime import date
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import security
from database import get_db
from services.payroll.access import require_payslip_workflow_operator
from services.payroll.notifications import deliver_notification_emails, email_delivery_configured
from services.payroll.orchestration_view import approve_and_publish, generate_for_period, orchestration_snapshot

router = APIRouter()


class GenerateRequest(BaseModel):
    pay_period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    payment_date: Optional[date] = None


class ApproveAndSendRequest(BaseModel):
    payroll_run_code: UUID
    payslip_codes: Optional[list[UUID]] = Field(default=None, max_length=1000)


@router.get("/orchestration/payroll")
def payroll_orchestration(
    payroll_run_code: UUID | None = Query(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Stages, payslip sheet, recipients and activity for one payroll run."""
    require_payslip_workflow_operator(current_user, db)
    snapshot = orchestration_snapshot(db, payroll_run_code=payroll_run_code)
    snapshot["email_configured"] = email_delivery_configured()
    return snapshot


@router.post("/orchestration/payroll/generate")
def payroll_orchestration_generate(
    body: GenerateRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Step 1: create the month's run if needed and generate draft payslip PDFs."""
    actor = require_payslip_workflow_operator(current_user, db)
    return generate_for_period(db, actor=actor, pay_period=body.pay_period, payment_date=body.payment_date)


@router.post("/orchestration/payroll/approve-and-send")
def payroll_orchestration_approve_and_send(
    body: ApproveAndSendRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Steps 2-3: approve drafts (all, or the selected ones), publish, and email each employee."""
    actor = require_payslip_workflow_operator(current_user, db)
    result, notification_codes = approve_and_publish(
        db, actor=actor, payroll_run_code=body.payroll_run_code,
        payslip_codes=body.payslip_codes,
    )
    background_tasks.add_task(deliver_notification_emails, notification_codes)
    result["emails_queued"] = len(notification_codes)
    return result
