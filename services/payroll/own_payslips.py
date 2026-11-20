"""Own published payslip reads for the authenticated member.

These helpers scope every query to ``member_id``. They do not grant access to
another person's payslip. Role checks for admin queues stay elsewhere.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from models.payroll.payslip_lines import nc_payslip_line
from models.payroll.payslips import nc_payslip
from services.payroll.payslip_documents import payslip_has_document
from services.payroll.payslip_versions import latest_payslip_version_filter


def _member_uuid(member_id) -> UUID:
    try:
        return member_id if isinstance(member_id, UUID) else UUID(str(member_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid user") from exc


def _own_published_query(db: Session, member_id, pay_period: str | None = None):
    member = _member_uuid(member_id)
    query = db.query(nc_payslip).filter(
        nc_payslip.job_code == member,
        nc_payslip.lifecycle_status == "published",
        nc_payslip.pay_period.isnot(None),
        latest_payslip_version_filter(published_only=True),
    )
    if pay_period:
        query = query.filter(nc_payslip.pay_period == pay_period)
    return query


def list_own_published_payslips(
    db: Session,
    member_id,
    *,
    pay_period: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    """Return the caller's latest published payslips, newest period first."""
    query = _own_published_query(db, member_id, pay_period)
    total = query.count()
    payslips = (
        query.order_by(
            nc_payslip.pay_period.desc(),
            nc_payslip.version.desc(),
            nc_payslip.published_at.desc(),
        )
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "payslips": [_summary(row) for row in payslips],
    }


def resolve_own_published_payslip(
    db: Session,
    member_id,
    *,
    payslip_code: UUID | None = None,
    pay_period: str | None = None,
) -> nc_payslip:
    """Load one own published payslip by code, period, or latest."""
    if payslip_code is not None:
        payslip = (
            _own_published_query(db, member_id)
            .filter(nc_payslip.payslip_code == payslip_code)
            .first()
        )
        if payslip is None:
            raise HTTPException(status_code=404, detail="Published payslip not found")
        return payslip

    query = _own_published_query(db, member_id, pay_period)
    payslip = query.order_by(
        nc_payslip.pay_period.desc(),
        nc_payslip.version.desc(),
        nc_payslip.published_at.desc(),
    ).first()
    if payslip is None:
        raise HTTPException(status_code=404, detail="Published payslip not found")
    return payslip


def own_published_payslip_detail(
    db: Session,
    member_id,
    *,
    payslip_code: UUID | None = None,
    pay_period: str | None = None,
) -> dict:
    """Return amounts and line items for one own published payslip."""
    payslip = resolve_own_published_payslip(
        db,
        member_id,
        payslip_code=payslip_code,
        pay_period=pay_period,
    )
    lines = (
        db.query(nc_payslip_line)
        .filter(nc_payslip_line.payslip_code == payslip.payslip_code)
        .order_by(nc_payslip_line.display_order.asc(), nc_payslip_line.line_key.asc())
        .all()
    )
    detail = _summary(payslip)
    detail["earnings"] = [
        _line(row) for row in lines if row.line_type == "earning"
    ]
    detail["deductions"] = [
        _line(row) for row in lines if row.line_type == "deduction"
    ]
    return detail


def _money(value) -> Optional[str]:
    if value is None:
        return None
    amount = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(amount, "f")


def _summary(payslip: nc_payslip) -> dict:
    return {
        "payslip_code": str(payslip.payslip_code),
        "pay_period": payslip.pay_period,
        "payslip_name": payslip.payslip_name,
        "version": payslip.version,
        "published_at": payslip.published_at,
        "lifecycle_status": payslip.lifecycle_status,
        "gross_earnings": _money(payslip.gross_earnings),
        "total_deductions": _money(payslip.total_deductions),
        "net_pay": _money(payslip.net_pay),
        "has_document": payslip_has_document(payslip),
    }


def _line(row: nc_payslip_line) -> dict:
    return {
        "line_key": row.line_key,
        "display_label": row.display_label,
        "amount": _money(row.amount),
        "line_type": row.line_type,
    }
