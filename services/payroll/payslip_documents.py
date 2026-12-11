"""Serve finalized cloud payslips through the authenticated employee endpoints."""

import re
from pathlib import PurePath

from fastapi import HTTPException
from fastapi.responses import Response

from services.payroll.storage import get_payslip_document_store
from services.payroll.storage.types import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_S3,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    StoredPayslipDocument,
)


def stored_ref_from_payslip(payslip) -> StoredPayslipDocument | None:
    """Resolve an explicit cloud locator; historical local paths are never served."""
    if getattr(payslip, "payslip_file_path", None):
        return None
    provider = payslip.payslip_storage_provider
    drive_id = (payslip.payslip_drive_file_id or "").strip()
    key = payslip.payslip_s3_object_key
    if provider == PROVIDER_GOOGLE_DRIVE and drive_id and key is None:
        return StoredPayslipDocument(
            provider=provider, drive_file_id=drive_id,
            drive_sha256=getattr(payslip, "payslip_drive_sha256", None),
        )
    if provider == PROVIDER_S3 and key and key.strip() and not drive_id:
        return StoredPayslipDocument(
            provider=provider, s3_object_key=key, s3_version_id=getattr(payslip, "payslip_s3_version_id", None)
        )
    return None


# Drive files are private to the service account, so a Drive viewer link would show the
# employee Google's request-access page. The app opens this authenticated backend route
# instead, which streams the PDF inline after the same owner check as Download.
BACKEND_VIEW_PATH = "/api/1.0/viewPayslip?payslip_code={payslip_code}"


def payslip_view_url(payslip) -> str | None:
    """Where this payslip's PDF can be viewed, or None.

    Drive: the authenticated backend view route (never a Drive URL). S3: a short-lived
    pre-signed URL. Call only after the owner check.
    """
    ref = stored_ref_from_payslip(payslip)
    if ref is None:
        return None
    if ref.provider == PROVIDER_GOOGLE_DRIVE:
        return BACKEND_VIEW_PATH.format(payslip_code=payslip.payslip_code)
    try:
        from services.payroll.storage.s3 import S3PayslipDocumentStore

        return S3PayslipDocumentStore().view_url(ref, filename=f"payslip-{payslip.pay_period}.pdf")
    except PayslipDocumentStorageError:
        return None


def payslip_has_document(payslip) -> bool:
    """Report whether the row carries a valid cloud locator."""
    return stored_ref_from_payslip(payslip) is not None


def serve_payslip_pdf(payslip, *, filename: str, inline: bool = False) -> Response:
    ref = stored_ref_from_payslip(payslip)
    if ref is None:
        raise HTTPException(status_code=404, detail="Payslip PDF is unavailable")
    try:
        document = get_payslip_document_store(provider=ref.provider).resolve(ref, filename=filename)
    except PayslipDocumentStorageConfigError as exc:
        raise HTTPException(status_code=503, detail="Payslip PDF storage is temporarily unavailable") from exc
    except PayslipDocumentStorageError as exc:
        if "temporarily unavailable" in str(exc).lower():
            raise HTTPException(status_code=503, detail="Payslip PDF storage is temporarily unavailable") from exc
        raise HTTPException(status_code=404, detail="Payslip PDF is unavailable") from exc

    download_name = re.sub(r"[^A-Za-z0-9._ -]", "_", PurePath(document.filename).name)
    disposition = "inline" if inline else "attachment"
    return Response(
        content=document.content,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store, private, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'{disposition}; filename="{download_name}"',
        },
    )
