"""Employee-owned payslip list and download endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from models.payroll.payslips import nc_payslip
from schemas.payroll.payslips import EmployeePayslipListItem, EmployeePayslipListResponse
from services.payroll.pdf_storage import private_pdf_response, resolve_stored_payslip_pdf
from services.payroll.payslip_versions import latest_payslip_version_filter


router = APIRouter()


@router.get("/getPayslip", response_model=EmployeePayslipListResponse)
def getPayslip(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Return the caller's latest published payslip(s), optionally for one month."""
    security.require_roles(current_user, db, (security.EMPLOYEE_ACCESS_LEVEL,))
    query = db.query(nc_payslip).filter(
        nc_payslip.job_code == current_user["member_id"],
        nc_payslip.lifecycle_status == "published",
        nc_payslip.pay_period.isnot(None),
        latest_payslip_version_filter(published_only=True),
    )
    if pay_period:
        query = query.filter(nc_payslip.pay_period == pay_period)
    total = query.count()
    payslips = query.order_by(
        nc_payslip.pay_period.desc(), nc_payslip.version.desc(), nc_payslip.published_at.desc()
    ).offset(offset).limit(limit).all()
    return EmployeePayslipListResponse(
        status="success", message="Published payslips fetched successfully", total=total, offset=offset, limit=limit,
        payslips=[EmployeePayslipListItem(
            payslip_code=str(payslip.payslip_code), pay_period=payslip.pay_period,
            payslip_name=payslip.payslip_name, version=payslip.version, published_at=payslip.published_at,
        ) for payslip in payslips],
    )


@router.get("/downloadFile")
def downloadFile(
    payslip_code: UUID = Query(...),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Download the caller's latest published payslip PDF by payslip ID."""
    security.require_roles(current_user, db, (security.EMPLOYEE_ACCESS_LEVEL,))
    payslip = db.query(nc_payslip).filter(
        nc_payslip.payslip_code == payslip_code,
        nc_payslip.job_code == current_user["member_id"],
        nc_payslip.lifecycle_status == "published",
        nc_payslip.pay_period.isnot(None),
        latest_payslip_version_filter(published_only=True),
    ).first()
    if not payslip or not payslip.payslip_file_path:
        raise HTTPException(status_code=404, detail="Published payslip not found")
    try:
        resolved = resolve_stored_payslip_pdf(payslip, unavailable_detail="Published payslip file is unavailable")
    except HTTPException:
        raise HTTPException(status_code=404, detail="Published payslip not found")
    return private_pdf_response(resolved)
