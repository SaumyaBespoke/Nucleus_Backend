"""Attach, resolve, and delete payslip PDFs through the configured store.

PDF bytes are still produced by ``generate_payslip_pdf``. This module only
persists and retrieves them through local or Google Drive storage.

Storage locators (coordinated with migration ``20261121_22`` and the
``nc_payslip`` ORM mapping):

- Local: ``payslip_storage_provider='local'`` and ``payslip_file_path``.
- Drive: ``payslip_storage_provider='google_drive'`` and ``payslip_drive_file_id``
  (``payslip_file_path`` is NULL).
- Transitional read support remains for legacy ``gdrive:<file_id>`` values in
  ``payslip_file_path`` created before the migration cutover.

Replacement retention: creating a corrected replacement draft attaches a new
PDF for the new payslip version. The superseded payslip's stored PDF is
retained for auditability and is not deleted automatically.

Historical Drive documents remain resolvable when the default provider is
``local``, provided ``PAYSLIP_GOOGLE_DRIVE_*`` credentials are configured.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

from services.payroll.pdf_generation import delete_generated_payslip, generate_payslip_pdf
from services.payroll.storage import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_LOCAL,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    ResolvedPayslipDocument,
    StoredPayslipDocument,
    get_payslip_document_store,
)

logger = logging.getLogger(__name__)

GDRIVE_LOCATOR_PREFIX = "gdrive:"


def encode_drive_locator(file_id: str) -> str:
    return f"{GDRIVE_LOCATOR_PREFIX}{file_id}"


def _normalize_optional_text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_payslip_locator(payslip) -> tuple[str | None, str | None]:
    """Return ``(provider, locator)`` from the payslip row.

    Dedicated ``payslip_storage_provider`` / ``payslip_drive_file_id`` values are
    authoritative when the provider column is set. Contradictory combinations
    and empty Drive identifiers raise ``PayslipDocumentStorageError``.
    """
    provider = _normalize_optional_text(getattr(payslip, "payslip_storage_provider", None))
    if provider is not None:
        provider = provider.lower()
    drive_id = _normalize_optional_text(getattr(payslip, "payslip_drive_file_id", None))
    path = _normalize_optional_text(getattr(payslip, "payslip_file_path", None))

    if provider == PROVIDER_GOOGLE_DRIVE:
        if not drive_id:
            raise PayslipDocumentStorageError("Payslip PDF storage locator is invalid")
        if path is not None:
            raise PayslipDocumentStorageError("Payslip PDF storage locator is inconsistent")
        return PROVIDER_GOOGLE_DRIVE, drive_id

    if provider == PROVIDER_LOCAL:
        if drive_id is not None:
            raise PayslipDocumentStorageError("Payslip PDF storage locator is inconsistent")
        if not path or path.startswith(GDRIVE_LOCATOR_PREFIX):
            raise PayslipDocumentStorageError("Payslip PDF storage locator is invalid")
        return PROVIDER_LOCAL, path

    if provider is not None:
        raise PayslipDocumentStorageError("Payslip PDF storage locator is invalid")

    # Transitional / pre-migration rows (provider unset).
    if path and path.startswith(GDRIVE_LOCATOR_PREFIX):
        file_id = path[len(GDRIVE_LOCATOR_PREFIX) :]
        if not file_id:
            raise PayslipDocumentStorageError("Payslip PDF storage locator is invalid")
        if drive_id is not None and drive_id != file_id:
            raise PayslipDocumentStorageError("Payslip PDF storage locator is inconsistent")
        return PROVIDER_GOOGLE_DRIVE, file_id

    if drive_id is not None and path is None:
        # Dedicated Drive id without provider (partial row) — treat as Drive.
        return PROVIDER_GOOGLE_DRIVE, drive_id

    if drive_id is not None and path is not None:
        raise PayslipDocumentStorageError("Payslip PDF storage locator is inconsistent")

    if path:
        return PROVIDER_LOCAL, path
    return None, None


def payslip_has_document(payslip) -> bool:
    """Return whether the payslip row names a valid document locator."""
    try:
        provider, locator = parse_payslip_locator(payslip)
    except PayslipDocumentStorageError:
        return False
    return bool(provider and locator)


def stored_ref_from_payslip(payslip) -> StoredPayslipDocument | None:
    provider, locator = parse_payslip_locator(payslip)
    if provider == PROVIDER_LOCAL and locator:
        return StoredPayslipDocument(provider=PROVIDER_LOCAL, local_path=locator)
    if provider == PROVIDER_GOOGLE_DRIVE and locator:
        return StoredPayslipDocument(provider=PROVIDER_GOOGLE_DRIVE, drive_file_id=locator)
    return None


def attach_generated_payslip_pdf(
    payslip,
    *,
    snapshot: dict,
    pay_period: str,
    employee_code: str | int,
    store=None,
) -> StoredPayslipDocument:
    """Generate a PDF, persist it, verify it, and set locator fields on ``payslip``.

    Local mode keeps the generated file under ``PAYSLIP_STORAGE_ROOT``.
    Google Drive mode uploads then deletes the temporary local file.

    If a Drive upload succeeds and a later step fails, the uploaded Drive object
    is deleted (best-effort) so the caller does not retain an orphaned file
    without a returned stored reference.
    """
    local_path = generate_payslip_pdf(snapshot, pay_period, str(payslip.payslip_code))
    document_store = store or get_payslip_document_store()
    uploaded: StoredPayslipDocument | None = None
    local_cleaned = False
    try:
        if document_store.provider == PROVIDER_LOCAL:
            document_store.verify_local_path(local_path)
            _assign_local_locator(payslip, local_path)
            return StoredPayslipDocument(provider=PROVIDER_LOCAL, local_path=local_path)

        year = str(pay_period).split("-", 1)[0]
        uploaded = document_store.upload_from_path(
            local_path,
            year=year,
            employee_code=str(employee_code),
            pay_period=pay_period,
            payslip_code=str(payslip.payslip_code),
        )
        delete_generated_payslip(local_path)
        local_cleaned = True
        _assign_drive_locator(payslip, uploaded.drive_file_id)
        return uploaded
    except Exception:
        if not local_cleaned:
            try:
                delete_generated_payslip(local_path)
            except Exception:
                logger.warning(
                    "payslip local temp cleanup failed after storage error",
                    exc_info=False,
                )
        if uploaded is not None:
            _best_effort_delete_uploaded(uploaded, store=document_store)
        raise


def _best_effort_delete_uploaded(stored: StoredPayslipDocument, *, store=None) -> None:
    try:
        delete_stored_payslip_document(stored, store=store)
    except Exception:
        logger.warning(
            "payslip Drive orphan cleanup failed after upload file_id=%s",
            (stored.drive_file_id or "")[:64],
            exc_info=False,
        )


def _supports_dedicated_storage_columns(payslip) -> bool:
    table = getattr(getattr(payslip, "__class__", None), "__table__", None)
    if table is None:
        return False
    return (
        "payslip_storage_provider" in table.c
        and "payslip_drive_file_id" in table.c
    )


def _assign_local_locator(payslip, local_path: str) -> None:
    if _supports_dedicated_storage_columns(payslip):
        payslip.payslip_storage_provider = PROVIDER_LOCAL
        payslip.payslip_drive_file_id = None
    payslip.payslip_file_path = local_path


def _assign_drive_locator(payslip, file_id: str | None) -> None:
    normalized = _normalize_optional_text(file_id)
    if not normalized:
        raise PayslipDocumentStorageError("Payslip PDF could not be stored")
    if _supports_dedicated_storage_columns(payslip):
        payslip.payslip_storage_provider = PROVIDER_GOOGLE_DRIVE
        payslip.payslip_drive_file_id = normalized
        payslip.payslip_file_path = None
        return
    # Fallback for non-ORM test doubles without mapped columns.
    payslip.payslip_file_path = encode_drive_locator(normalized)


def delete_stored_payslip_document(stored: StoredPayslipDocument | None, *, store=None) -> None:
    """Best-effort cleanup after a failed database commit."""
    if stored is None:
        return
    if stored.provider == PROVIDER_LOCAL:
        delete_generated_payslip(stored.local_path)
        return
    document_store = store or get_payslip_document_store(provider=PROVIDER_GOOGLE_DRIVE)
    try:
        document_store.delete(stored)
    except Exception:
        logger.warning(
            "payslip Drive delete failed file_id=%s",
            (stored.drive_file_id or "")[:64],
            exc_info=False,
        )


def load_payslip_document(
    payslip,
    *,
    unavailable_detail: str = "Payslip PDF is unavailable",
    store=None,
) -> ResolvedPayslipDocument:
    """Load a private PDF for download or publication verification."""
    try:
        ref = stored_ref_from_payslip(payslip)
    except PayslipDocumentStorageError as exc:
        raise HTTPException(status_code=409, detail=unavailable_detail) from exc
    if ref is None:
        raise HTTPException(status_code=409, detail=unavailable_detail)
    filename = f"{getattr(payslip, 'payslip_name', None) or 'payslip'}.pdf"
    if not filename.lower().endswith(".pdf"):
        filename = f"{filename}.pdf"
    try:
        document_store = store or get_payslip_document_store(provider=ref.provider)
    except PayslipDocumentStorageConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail="Payslip PDF storage is temporarily unavailable",
        ) from exc
    try:
        return document_store.resolve(ref, filename=filename)
    except PayslipDocumentStorageConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail="Payslip PDF storage is temporarily unavailable",
        ) from exc
    except PayslipDocumentStorageError as exc:
        detail = str(exc)
        if "temporarily unavailable" in detail.lower():
            raise HTTPException(
                status_code=503,
                detail="Payslip PDF storage is temporarily unavailable",
            ) from exc
        raise HTTPException(status_code=409, detail=unavailable_detail) from exc


def verify_payslip_document_available(
    payslip,
    *,
    unavailable_detail: str = "Payslip PDF is unavailable",
    store=None,
) -> None:
    """Publication gate: the stored PDF must exist and be readable."""
    load_payslip_document(
        payslip,
        unavailable_detail=unavailable_detail,
        store=store,
    )


def serve_payslip_pdf(
    payslip,
    *,
    unavailable_detail: str = "Payslip PDF is unavailable",
    filename: str | None = None,
    store=None,
) -> Response:
    """Return a private PDF response for local or Drive storage."""
    document = load_payslip_document(
        payslip,
        unavailable_detail=unavailable_detail,
        store=store,
    )
    download_name = filename or document.filename
    headers = {
        "Cache-Control": "no-store, private, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
        "X-Content-Type-Options": "nosniff",
    }
    if document.path:
        return FileResponse(
            path=document.path,
            filename=download_name,
            media_type="application/pdf",
            headers=headers,
        )
    if document.content is None:
        raise HTTPException(status_code=409, detail=unavailable_detail)
    headers["Content-Disposition"] = f'attachment; filename="{Path(download_name).name}"'
    return Response(content=document.content, media_type="application/pdf", headers=headers)
