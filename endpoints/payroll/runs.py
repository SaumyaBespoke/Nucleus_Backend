"""HTTP endpoints for Payroll Admin monthly payroll runs."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

import security
from database import get_db
from models.payroll.audit import nc_payroll_audit_event
from models.payroll.runs import nc_payroll_run
from models.payroll.payslips import nc_payslip
from schemas.payroll.runs import (
    CalculatePayrollRunRequest, CalculatePayrollRunResponse,
    CreatePayrollRunRequest, CreatePayrollRunResponse,
    MissingPayrollEmployeeItem, PayrollAuditEventItem, PayrollAuditEventListResponse,
    PayrollRunCompletenessResponse, PayrollRunItem, PayrollRunListResponse,
    PayrollRunSummaryResponse, PublishPayrollRunRequest, PublishPayrollRunResponse,
)
from services.payroll.notifications import deliver_notification_emails
from services.payroll.audit import record_payroll_event
from services.payroll.calculation import calculate_payroll_run
from services.payroll.workflow import payroll_run_completeness, publish_payroll_run
from services.payroll.access import require_payslip_workflow_operator
from services.payroll.payslip_versions import latest_payslip_version_filter


router = APIRouter()


def _run_item(payroll_run: nc_payroll_run) -> PayrollRunItem:
    return PayrollRunItem(
        payroll_run_code=str(payroll_run.payroll_run_code), pay_period=payroll_run.pay_period,
        lifecycle_status=payroll_run.lifecycle_status, created_at=payroll_run.created_at,
        published_at=payroll_run.published_at,
    )


def _locked_payroll_run(db: Session, payroll_run_code: UUID) -> nc_payroll_run:
    payroll_run = db.query(nc_payroll_run).filter(
        nc_payroll_run.payroll_run_code == payroll_run_code
    ).with_for_update().first()
    if not payroll_run:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    return payroll_run


@router.post("/createPayrollRun", response_model=CreatePayrollRunResponse, status_code=status.HTTP_201_CREATED)
def createPayrollRun(payroll_run_request: CreatePayrollRunRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Start one Payroll Admin workspace for a monthly pay period."""
    payroll_admin = require_payslip_workflow_operator(current_user, db)
    payroll_run = nc_payroll_run(pay_period=payroll_run_request.pay_period, lifecycle_status="preparing", created_by=payroll_admin.user_id)
    try:
        db.add(payroll_run)
        db.flush()
        record_payroll_event(db, actor_user_id=payroll_admin.user_id, action="payroll_run_created", payroll_run_code=payroll_run.payroll_run_code, details={"pay_period": payroll_run.pay_period})
        db.commit()
        db.refresh(payroll_run)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A payroll run already exists for this pay period")
    except SQLAlchemyError:
        db.rollback()
        raise
    return CreatePayrollRunResponse(status="success", message="Payroll run created successfully", payroll_run=_run_item(payroll_run))


@router.get("/getPayrollRuns", response_model=PayrollRunListResponse)
def getPayrollRuns(
    current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db),
    lifecycle_status: str | None = Query(default=None, pattern=r"^(preparing|partially_published|published)$"),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=20, ge=1, le=100),
):
    """List monthly payroll workspaces for Payroll Admin."""
    require_payslip_workflow_operator(current_user, db)
    query = db.query(nc_payroll_run)
    if lifecycle_status:
        query = query.filter(nc_payroll_run.lifecycle_status == lifecycle_status)
    total = query.count()
    payroll_runs = query.order_by(nc_payroll_run.pay_period.desc()).offset(offset).limit(limit).all()
    return PayrollRunListResponse(status="success", message="Payroll runs fetched successfully", total=total, offset=offset, limit=limit, payroll_runs=[_run_item(item) for item in payroll_runs])


@router.post("/calculatePayrollRun", response_model=CalculatePayrollRunResponse, status_code=status.HTTP_201_CREATED)
def calculatePayrollRun(calculation_request: CalculatePayrollRunRequest, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Create first-time draft payslips from saved salary structures.

    A completed month may accept explicitly selected employees who do not yet
    have a payslip. It never recalculates existing payslips in that month.
    """
    payroll_admin = require_payslip_workflow_operator(current_user, db)
    payroll_run = _locked_payroll_run(db, calculation_request.payroll_run_code)
    if payroll_run.lifecycle_status not in ("preparing", "partially_published", "published"):
        raise HTTPException(status_code=409, detail="This payroll run cannot accept additional payslips")
    if payroll_run.lifecycle_status == "published" and not calculation_request.employee_user_ids:
        raise HTTPException(
            status_code=409,
            detail="Select one or more employees when adding payslips to a published payroll run",
        )
    result = calculate_payroll_run(db, payroll_run=payroll_run, payroll_admin=payroll_admin, calculation_request=calculation_request)
    return CalculatePayrollRunResponse(
        status="success",
        message="Draft payslips and PDFs generated successfully",
        payroll_run_code=str(payroll_run.payroll_run_code),
        pay_period=payroll_run.pay_period,
        generated_payslip_count=result.generated_payslip_count,
        skipped_employees=result.skipped_employees,
    )


@router.get("/getPayrollRunSummary", response_model=PayrollRunSummaryResponse)
def getPayrollRunSummary(payroll_run_code: UUID = Query(...), current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Return Payroll Admin totals and lifecycle counts for one payroll month."""
    require_payslip_workflow_operator(current_user, db)
    payroll_run = db.query(nc_payroll_run).filter(nc_payroll_run.payroll_run_code == payroll_run_code).first()
    if not payroll_run:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    rows = db.query(
        nc_payslip.lifecycle_status, func.count(nc_payslip.payslip_code),
    ).filter(
        nc_payslip.payroll_run_code == payroll_run.payroll_run_code,
        latest_payslip_version_filter(),
    ).group_by(nc_payslip.lifecycle_status).all()
    status_counts = {row[0]: row[1] for row in rows}
    published_totals = db.query(
        func.count(nc_payslip.payslip_code),
        func.coalesce(func.sum(nc_payslip.gross_earnings), 0),
        func.coalesce(func.sum(nc_payslip.total_deductions), 0),
        func.coalesce(func.sum(nc_payslip.net_pay), 0),
    ).filter(
        nc_payslip.payroll_run_code == payroll_run.payroll_run_code,
        nc_payslip.lifecycle_status == "published",
        latest_payslip_version_filter(published_only=True),
    ).one()
    return PayrollRunSummaryResponse(
        status="success", message="Payroll run summary fetched successfully", payroll_run_code=str(payroll_run.payroll_run_code),
        pay_period=payroll_run.pay_period, lifecycle_status=payroll_run.lifecycle_status, total_payslips=sum(status_counts.values()),
        draft_count=status_counts.get("draft", 0), reviewed_count=status_counts.get("reviewed", 0),
        rejected_count=status_counts.get("rejected", 0), published_count=status_counts.get("published", 0),
        financial_published_payslip_count=int(published_totals[0]),
        # Financial totals deliberately show only the last published version
        # for each employee. Drafts/rejections are review work, not payroll
        # that has been paid or made visible to the employee.
        gross_earnings=Decimal(str(published_totals[1])),
        total_deductions=Decimal(str(published_totals[2])),
        net_pay=Decimal(str(published_totals[3])),
    )


@router.get("/getPayrollAuditEvents", response_model=PayrollAuditEventListResponse)
def getPayrollAuditEvents(
    current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db),
    payroll_run_code: UUID | None = Query(default=None), payslip_code: UUID | None = Query(default=None),
    date_from: date | None = Query(default=None), date_to: date | None = Query(default=None),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
):
    """Let Payroll Admin review a deliberately scoped slice of audit history."""
    require_payslip_workflow_operator(current_user, db)

    has_date_range = date_from is not None or date_to is not None
    if (date_from is None) != (date_to is None):
        raise HTTPException(
            status_code=422,
            detail="Provide both date_from and date_to when filtering audit events by date",
        )
    if not payroll_run_code and not payslip_code and not has_date_range:
        raise HTTPException(
            status_code=422,
            detail="Provide payroll_run_code, payslip_code, or a date range to view payroll audit events",
        )
    if date_from and date_to:
        if date_from > date_to:
            raise HTTPException(status_code=422, detail="date_from must not be after date_to")

    query = db.query(nc_payroll_audit_event)
    if payroll_run_code:
        query = query.filter(nc_payroll_audit_event.payroll_run_code == payroll_run_code)
    if payslip_code:
        query = query.filter(nc_payroll_audit_event.payslip_code == payslip_code)
    if date_from and date_to:
        start = datetime.combine(date_from, time.min, tzinfo=timezone.utc)
        end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=timezone.utc)
        query = query.filter(
            nc_payroll_audit_event.created_at >= start,
            nc_payroll_audit_event.created_at < end,
        )
    total = query.count()
    events = query.order_by(nc_payroll_audit_event.created_at.desc()).offset(offset).limit(limit).all()
    return PayrollAuditEventListResponse(
        status="success", message="Payroll audit events fetched successfully", total=total, offset=offset, limit=limit,
        audit_events=[PayrollAuditEventItem(
            audit_event_code=str(event.audit_event_code), action=event.action,
            payroll_run_code=str(event.payroll_run_code) if event.payroll_run_code else None,
            payslip_code=str(event.payslip_code) if event.payslip_code else None,
            employee_user_id=str(event.employee_user_id) if event.employee_user_id else None,
            details=event.details or {}, created_at=event.created_at,
        ) for event in events],
    )


@router.get("/getPayrollRunCompleteness", response_model=PayrollRunCompletenessResponse)
def getPayrollRunCompleteness(
    payroll_run_code: UUID = Query(...), current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db),
    missing_basis: str = Query(default="linked", pattern=r"^(linked|published)$"),
    offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
):
    """Report eligible employees who do not yet have a payslip in one payroll run."""
    require_payslip_workflow_operator(current_user, db)
    payroll_run = db.query(nc_payroll_run).filter(nc_payroll_run.payroll_run_code == payroll_run_code).first()
    if not payroll_run:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    result = payroll_run_completeness(db, payroll_run=payroll_run, missing_basis=missing_basis, offset=offset, limit=limit)
    return PayrollRunCompletenessResponse(
        status="success", message="Payroll run completeness fetched successfully", payroll_run_code=str(payroll_run.payroll_run_code), pay_period=payroll_run.pay_period,
        missing_basis=missing_basis, offset=offset,
        limit=limit, expected_employee_count=result["expected_employee_count"], linked_payslip_count=result["linked_payslip_count"],
        published_payslip_count=result["published_payslip_count"], missing_employee_count=result["missing_employee_count"],
        missing_employees=[MissingPayrollEmployeeItem(employee_user_id=str(employee.user_id), first_name=employee.firstName, last_name=employee.lastName) for employee in result["missing_employees"]],
    )


@router.post("/publishPayrollRun", response_model=PublishPayrollRunResponse)
def publishPayrollRun(
    publish_request: PublishPayrollRunRequest, background_tasks: BackgroundTasks,
    current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db),
):
    """Publish every currently reviewed payslip in one payroll month atomically."""
    payroll_admin = require_payslip_workflow_operator(current_user, db)
    payroll_run = _locked_payroll_run(db, publish_request.payroll_run_code)
    if payroll_run.lifecycle_status not in ("preparing", "partially_published", "published"):
        raise HTTPException(status_code=409, detail="This payroll run cannot publish reviewed payslips")
    payslips, notification_codes, published_at = publish_payroll_run(db, payroll_run=payroll_run, payroll_admin=payroll_admin)
    background_tasks.add_task(deliver_notification_emails, notification_codes)
    message = "Payroll run published successfully" if payroll_run.lifecycle_status == "published" else "Reviewed payslips published; payroll run remains open"
    return PublishPayrollRunResponse(status="success", message=message, payroll_run_code=str(payroll_run.payroll_run_code), lifecycle_status=payroll_run.lifecycle_status, published_payslip_count=len(payslips), published_at=published_at)
