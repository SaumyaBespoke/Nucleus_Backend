"""Own published cloud payslip reads for the authenticated member.

These helpers scope every query to ``member_id``. They do not grant access to
another person's payslip.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session, load_only

from models.payroll.payslips import nc_payslip
from services.payroll.payslip_documents import payslip_has_document, payslip_view_url
from services.payroll.payslip_versions import latest_payslip_version_filter
from services.payroll.storage.types import PROVIDER_GOOGLE_DRIVE, PROVIDER_S3


def _member_uuid(member_id) -> UUID:
    try:
        return member_id if isinstance(member_id, UUID) else UUID(str(member_id))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid user") from exc


def _own_published_query(db: Session, member_id, pay_period: str | None = None):
    member = _member_uuid(member_id)
    query = db.query(nc_payslip).options(load_only(
        nc_payslip.payslip_code,
        nc_payslip.pay_period,
        nc_payslip.payslip_name,
        nc_payslip.payslip_storage_provider,
        nc_payslip.payslip_drive_file_id,
        nc_payslip.payslip_drive_sha256,
        nc_payslip.payslip_file_path,
        nc_payslip.payslip_s3_object_key,
        nc_payslip.payslip_s3_version_id,
    )).filter(
        nc_payslip.job_code == member,
        nc_payslip.lifecycle_status == "published",
        nc_payslip.payslip_storage_provider.in_((PROVIDER_GOOGLE_DRIVE, PROVIDER_S3)),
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
        "payslips": [
            {
                "payslip_code": str(row.payslip_code),
                "pay_period": row.pay_period,
                "has_document": payslip_has_document(row),
                "view_url": payslip_view_url(row),
            }
            for row in payslips
        ],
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
