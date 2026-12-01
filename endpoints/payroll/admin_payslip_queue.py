"""Payroll Admin payslip queue and private PDF download endpoints."""

from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

import security
from database import get_db
from models.payroll.payslips import nc_payslip
from models.payroll.runs import nc_payroll_run
from models.user import nc_user
from schemas.payroll.payslips import (
    AdminPayslipListItem,
    AdminPayslipListResponse,
    MissingPayslipDocumentItem,
    MissingPayslipDocumentResponse,
    UnreadablePayslipDocumentItem,
    UnreadablePayslipDocumentResponse,
)
from services.payroll.masking import admin_may_view_amounts, mask_amount
from services.payroll.payslip_documents import serve_payslip_pdf
from services.payroll.missing_documents import list_payslips_missing_documents
from services.payroll.storage_reconciliation import list_payslips_unreadable_documents
from services.payroll.access import require_payslip_workflow_operator
from services.payroll.payslip_versions import latest_payslip_version_filter


router = APIRouter()


@router.get("/getAdminPayslips", response_model=AdminPayslipListResponse)
def getAdminPayslips(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    payroll_run_code: UUID = Query(...),
    lifecycle_status: str | None = Query(default=None, pattern=r"^(draft|reviewed|rejected|published)$"),
    include_history: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Return a Payroll Admin's payslip queue for one selected monthly run."""
    require_payslip_workflow_operator(current_user, db)
    payroll_run = db.query(nc_payroll_run).filter(nc_payroll_run.payroll_run_code == payroll_run_code).first()
    if not payroll_run:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    latest_version_filter = latest_payslip_version_filter()
    queue_filter = [] if include_history else [latest_version_filter]
    status_counts = dict(
        db.query(nc_payslip.lifecycle_status, func.count(nc_payslip.payslip_code))
        .filter(nc_payslip.payroll_run_code == payroll_run_code, *queue_filter)
        .group_by(nc_payslip.lifecycle_status)
        .all()
    )
    query = db.query(nc_payslip, nc_user).join(nc_user, nc_user.user_id == nc_payslip.job_code).filter(
        nc_payslip.payroll_run_code == payroll_run_code, *queue_filter
    )
    if lifecycle_status:
        query = query.filter(nc_payslip.lifecycle_status == lifecycle_status)
    total = query.count()
    rows = query.order_by(nc_payslip.created_at.desc(), nc_payslip.payslip_code.desc()).offset(offset).limit(limit).all()
    return AdminPayslipListResponse(
        status="success", message="Payroll Admin payslip queue fetched successfully",
        payroll_run_code=str(payroll_run.payroll_run_code), pay_period=payroll_run.pay_period,
        total=total, offset=offset, limit=limit, draft_count=status_counts.get("draft", 0),
        reviewed_count=status_counts.get("reviewed", 0), rejected_count=status_counts.get("rejected", 0),
        published_count=status_counts.get("published", 0),
        payslips=[AdminPayslipListItem(
            payslip_code=str(payslip.payslip_code), employee_user_id=str(employee.user_id),
            employee_first_name=employee.firstName, employee_last_name=employee.lastName,
            pay_period=payslip.pay_period, payslip_name=payslip.payslip_name,
            lifecycle_status=payslip.lifecycle_status, version=payslip.version,
            created_at=payslip.created_at, reviewed_at=payslip.reviewed_at,
            rejected_at=payslip.rejected_at, rejection_reason=payslip.rejection_reason,
            published_at=payslip.published_at,
            **_queue_amounts(payslip),
        ) for payslip, employee in rows],
    )


def _queue_amounts(payslip) -> dict:
    """Real figures while a payslip is under review; masked once published."""
    if admin_may_view_amounts(payslip):
        return {
            "gross_earnings": _money(payslip.gross_earnings),
            "total_deductions": _money(payslip.total_deductions),
            "net_pay": _money(payslip.net_pay),
            "amounts_masked": False,
        }
    return {
        "gross_earnings": mask_amount(payslip.gross_earnings),
        "total_deductions": mask_amount(payslip.total_deductions),
        "net_pay": mask_amount(payslip.net_pay),
        "amounts_masked": True,
    }


def _money(value):
    return None if value is None else format(Decimal(str(value)), "f")


@router.get("/downloadAdminPayslip")
def downloadAdminPayslip(
    payslip_code: UUID = Query(...),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Let a Payroll Admin download an unpublished payslip version for review.

    Draft, reviewed and rejected versions are open to the reviewer. A
    published payslip carries real salary figures that belong to the employee
    alone, so it is refused here unless the admin is that employee.
    """
    admin = require_payslip_workflow_operator(current_user, db)
    payslip = db.query(nc_payslip).filter(
        nc_payslip.payslip_code == payslip_code,
    ).first()
    if not payslip:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if not admin_may_view_amounts(payslip) and payslip.job_code != admin.user_id:
        raise HTTPException(
            status_code=403,
            detail="A published payslip can only be opened by the employee it belongs to",
        )
    return serve_payslip_pdf(payslip)


@router.get("/listPayslipsMissingDocuments", response_model=MissingPayslipDocumentResponse)
def listPayslipsMissingDocuments(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    lifecycle_status: str | None = Query(
        default=None,
        pattern=r"^(draft|reviewed|rejected|published)$",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
):
    """Report payslips that have no stored PDF. Does not regenerate files."""
    require_payslip_workflow_operator(current_user, db)
    result = list_payslips_missing_documents(
        db,
        pay_period=pay_period,
        lifecycle_status=lifecycle_status,
        offset=offset,
        limit=limit,
    )
    return MissingPayslipDocumentResponse(
        status="success",
        message="Payslips missing documents listed successfully",
        total=result["total"],
        offset=result["offset"],
        limit=result["limit"],
        missing_count=result["missing_count"],
        payslips=[MissingPayslipDocumentItem(**item) for item in result["payslips"]],
    )


@router.get("/listPayslipsUnreadableDocuments", response_model=UnreadablePayslipDocumentResponse)
def listPayslipsUnreadableDocuments(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    lifecycle_status: str | None = Query(
        default=None,
        pattern=r"^(draft|reviewed|rejected|published)$",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
):
    """Report payslips whose locator no longer resolves. Does not delete files."""
    require_payslip_workflow_operator(current_user, db)
    result = list_payslips_unreadable_documents(
        db,
        pay_period=pay_period,
        lifecycle_status=lifecycle_status,
        offset=offset,
        limit=limit,
    )
    return UnreadablePayslipDocumentResponse(
        status="success",
        message="Payslips with unreadable documents listed successfully",
        total=result["total"],
        offset=result["offset"],
        limit=result["limit"],
        unreadable_count=result["unreadable_count"],
        payslips=[
            UnreadablePayslipDocumentItem(
                payslip_code=item["payslip_code"],
                employee_user_id=item.get("employee_user_id"),
                pay_period=item.get("pay_period"),
                lifecycle_status=item["lifecycle_status"],
                version=item["version"],
                payslip_storage_provider=item.get("payslip_storage_provider"),
                reason=item["reason"],
            )
            for item in result["payslips"]
        ],
    )
