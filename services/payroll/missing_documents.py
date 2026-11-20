"""Report payslips that have no stored PDF locator.

This does not regenerate PDFs. Historical regeneration must be an explicit,
audited operation that uses the immutable calculation snapshot.

Supports:
- Local ``payslip_file_path`` values
- Transitional ``gdrive:<file_id>`` locators
- Dedicated ``payslip_storage_provider`` / ``payslip_drive_file_id`` columns
"""

from __future__ import annotations

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from models.payroll.payslips import nc_payslip
from services.payroll.payslip_documents import (
    GDRIVE_LOCATOR_PREFIX,
    parse_payslip_locator,
    payslip_has_document,
)
from services.payroll.storage import PROVIDER_GOOGLE_DRIVE, PROVIDER_LOCAL, PayslipDocumentStorageError


def _missing_document_sql_filter():
    """SQL prefilter for rows that may lack a document locator.

    Excludes rows that already carry a local path, transitional Drive locator,
    or dedicated Drive file id. Final classification still uses
    ``payslip_has_document`` so contradictory rows are not miscounted as
    present.
    """
    path = nc_payslip.payslip_file_path
    drive_id = nc_payslip.payslip_drive_file_id
    provider = nc_payslip.payslip_storage_provider
    has_local_path = and_(
        path.isnot(None),
        path != "",
        ~path.startswith(GDRIVE_LOCATOR_PREFIX),
    )
    has_gdrive_locator = and_(
        path.isnot(None),
        path.startswith(GDRIVE_LOCATOR_PREFIX),
        path != GDRIVE_LOCATOR_PREFIX,
    )
    has_drive_column = and_(
        drive_id.isnot(None),
        drive_id != "",
        or_(provider == PROVIDER_GOOGLE_DRIVE, provider.is_(None)),
        or_(path.is_(None), path == ""),
    )
    contradictory = and_(
        drive_id.isnot(None),
        drive_id != "",
        path.isnot(None),
        path != "",
    )
    apparently_present = or_(has_local_path, has_gdrive_locator, has_drive_column)
    return or_(~apparently_present, contradictory)


def _storage_summary(row) -> dict:
    try:
        provider, locator = parse_payslip_locator(row)
    except PayslipDocumentStorageError:
        provider, locator = None, None
    has_local = provider == PROVIDER_LOCAL and bool(locator)
    has_drive = provider == PROVIDER_GOOGLE_DRIVE and bool(locator)
    return {
        "payslip_storage_provider": provider,
        "has_local_path": has_local,
        "has_drive_file_id": has_drive,
    }


def list_payslips_missing_documents(
    db: Session,
    *,
    pay_period: str | None = None,
    lifecycle_status: str | None = None,
    offset: int = 0,
    limit: int = 100,
) -> dict:
    """Return payslip rows with no valid local path and no Drive locator."""
    query = db.query(nc_payslip).filter(_missing_document_sql_filter())
    if pay_period:
        query = query.filter(nc_payslip.pay_period == pay_period)
    if lifecycle_status:
        query = query.filter(nc_payslip.lifecycle_status == lifecycle_status)

    candidates = (
        query.order_by(
            nc_payslip.pay_period.desc().nullslast(),
            nc_payslip.created_at.desc(),
        ).all()
    )
    missing = [row for row in candidates if not payslip_has_document(row)]
    page = missing[offset : offset + limit]
    return {
        "total": len(missing),
        "offset": offset,
        "limit": limit,
        "missing_count": len(missing),
        "payslips": [
            {
                "payslip_code": str(row.payslip_code),
                "employee_user_id": str(row.job_code) if row.job_code else None,
                "pay_period": row.pay_period,
                "lifecycle_status": row.lifecycle_status,
                "version": row.version,
                **_storage_summary(row),
            }
            for row in page
        ],
    }
