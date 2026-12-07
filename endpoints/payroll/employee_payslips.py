"""List and serve finalized payslips for their authenticated owner."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

import security
from database import get_db
from services.payroll.own_payslips import list_own_published_payslips, resolve_own_published_payslip
from services.payroll.payslip_documents import serve_payslip_pdf


class PayslipListItem(BaseModel):
    payslip_code: UUID
    pay_period: str
    has_document: bool


class PayslipList(BaseModel):
    total: int
    offset: int
    limit: int
    payslips: list[PayslipListItem]


router = APIRouter()


@router.get("/getPayslip", response_model=PayslipList)
def getPayslip(
    response: Response,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
    pay_period: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
):
    user = security.get_request_user(current_user, db)
    response.headers["Cache-Control"] = "private, no-store"
    return list_own_published_payslips(db, user.user_id, pay_period=pay_period, offset=offset, limit=limit)


@router.get("/viewPayslip")
@router.get("/downloadFile")
def own_payslip_file(
    request: Request,
    payslip_code: UUID,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    user = security.get_request_user(current_user, db)
    payslip = resolve_own_published_payslip(db, user.user_id, payslip_code=payslip_code)
    return serve_payslip_pdf(
        payslip,
        filename=f"payslip-{payslip.pay_period}.pdf",
        inline=request.scope["route"].path.endswith("/viewPayslip"),
    )
