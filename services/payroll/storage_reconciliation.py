"""Administrative reports for payslip storage reconciliation.

Automatic deletion of unreferenced Google Drive objects is intentionally not
implemented: Drive folder trees may contain shared or manually uploaded files,
and filenames are not globally unique across Drive. Operators should:

1. Use ``listPayslipsMissingDocuments`` for rows with no locator.
2. Use ``listPayslipsUnreadableDocuments`` for rows whose locator no longer
   resolves (missing local file, deleted Drive object, or Drive outage).
3. Inspect the configured payslip Drive root manually for objects whose
   ``{pay_period}_{payslip_code}.pdf`` name does not match any ``nc_payslip``
   row — do not bulk-delete without that cross-check.

Superseded payslip PDFs are retained on replacement for auditability.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from models.payroll.payslips import nc_payslip
from services.payroll.payslip_documents import (
    payslip_has_document,
    stored_ref_from_payslip,
)
from services.payroll.storage import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_LOCAL,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    get_payslip_document_store,
)


def list_payslips_unreadable_documents(
    db: Session,
    *,
    pay_period: str | None = None,
    lifecycle_status: str | None = None,
    offset: int = 0,
    limit: int = 100,
    store=None,
) -> dict:
    """Return payslips that name a locator but whose stored PDF is not readable.

    Does not delete Drive or local files. Configuration failures are reported
    as ``storage_unavailable`` rather than treated as missing locators.
    """
    query = db.query(nc_payslip)
    if pay_period:
        query = query.filter(nc_payslip.pay_period == pay_period)
    if lifecycle_status:
        query = query.filter(nc_payslip.lifecycle_status == lifecycle_status)

    rows = query.order_by(
        nc_payslip.pay_period.desc().nullslast(),
        nc_payslip.created_at.desc(),
    ).all()

    unreadable: list[dict] = []
    for row in rows:
        if not payslip_has_document(row):
            continue
        try:
            ref = stored_ref_from_payslip(row)
        except PayslipDocumentStorageError:
            unreadable.append(_item(row, reason="invalid_locator"))
            continue
        if ref is None:
            continue
        try:
            document_store = store or get_payslip_document_store(provider=ref.provider)
            if not document_store.exists(ref):
                unreadable.append(_item(row, reason="missing_stored_file", provider=ref.provider))
        except PayslipDocumentStorageConfigError:
            unreadable.append(
                _item(row, reason="storage_unavailable", provider=ref.provider)
            )
        except PayslipDocumentStorageError as exc:
            reason = (
                "storage_unavailable"
                if "temporarily unavailable" in str(exc).lower()
                else "missing_stored_file"
            )
            unreadable.append(_item(row, reason=reason, provider=ref.provider))

    page = unreadable[offset : offset + limit]
    return {
        "total": len(unreadable),
        "offset": offset,
        "limit": limit,
        "unreadable_count": len(unreadable),
        "payslips": page,
    }


def _item(row, *, reason: str, provider: str | None = None) -> dict:
    return {
        "payslip_code": str(row.payslip_code),
        "employee_user_id": str(row.job_code) if row.job_code else None,
        "pay_period": row.pay_period,
        "lifecycle_status": row.lifecycle_status,
        "version": row.version,
        "payslip_storage_provider": provider
        or getattr(row, "payslip_storage_provider", None),
        "reason": reason,
        "provider_local": PROVIDER_LOCAL,
        "provider_google_drive": PROVIDER_GOOGLE_DRIVE,
    }
