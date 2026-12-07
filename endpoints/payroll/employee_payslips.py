"""Employee-owned payslip list and download endpoints.

Any authenticated Nucleus member may read or download their own published
payslips. The query is always scoped to the token member id. Admin queue
downloads remain on the Payroll Admin routes.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

import security
from database import get_db
from schemas.payroll.payslips import (
    EmployeePayslipDetailResponse,
    EmployeePayslipListItem,
    EmployeePayslipListResponse,
)
from services.payroll.own_payslips import (
    list_own_published_payslips,
    own_published_payslip_detail,
    resolve_own_published_payslip,
)
from services.payroll.masking import (
    mask_payslip_detail,
    mask_payslip_summary,
    may_view_own_amounts_on_screen,
)
from services.payroll.payslip_documents import payslip_has_document, serve_payslip_pdf


router = APIRouter()


@router.get("/getPayslip", response_model=EmployeePayslipListResponse)
def getPayslip(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Return the caller's latest published payslip(s), optionally for one month.

    Amounts are masked. Real figures are in the downloaded PDF.
    """
    user = security.get_request_user(current_user, db)
    result = list_own_published_payslips(
        db,
        user.user_id,
        pay_period=pay_period,
        offset=offset,
        limit=limit,
    )
    return EmployeePayslipListResponse(
        status="success",
        message="Published payslips fetched successfully",
        total=result["total"],
        offset=result["offset"],
        limit=result["limit"],
        # The list UI never carries real salary figures.
        payslips=[EmployeePayslipListItem(**mask_payslip_summary(item)) for item in result["payslips"]],
    )


@router.get("/getPayslipDetail", response_model=EmployeePayslipDetailResponse)
def getPayslipDetail(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    payslip_code: UUID | None = Query(default=None),
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
):
    """Return one of the caller's published payslips.

    Amounts are masked for Employees, Managers and HR Admins (they download
    the PDF instead); only a Payroll Admin or Super Admin owner gets figures.
    """
    user = security.get_request_user(current_user, db)
    detail = own_published_payslip_detail(
        db,
        user.user_id,
        payslip_code=payslip_code,
        pay_period=pay_period,
    )
    if not may_view_own_amounts_on_screen(user):
        detail = mask_payslip_detail(detail)
    return EmployeePayslipDetailResponse(
        status="success",
        message="Published payslip detail fetched successfully",
        **detail,
    )


@router.get("/downloadFile")
def downloadFile(
    payslip_code: UUID = Query(...),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Download the caller's latest published payslip PDF by payslip ID."""
    user = security.get_request_user(current_user, db)
    payslip = resolve_own_published_payslip(
        db,
        user.user_id,
        payslip_code=payslip_code,
    )
    if not payslip_has_document(payslip):
        raise HTTPException(status_code=404, detail="Published payslip file is unavailable")
    try:
        return serve_payslip_pdf(
            payslip,
            unavailable_detail="Published payslip file is unavailable",
        )
    except HTTPException:
        raise HTTPException(status_code=404, detail="Published payslip not found")
