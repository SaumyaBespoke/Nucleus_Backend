"""Compatibility helpers for payslip PDF storage roots and private responses.

Document attach/resolve/delete for local and Google Drive live in
``services.payroll.payslip_documents``. This module keeps the historical
``PAYSLIP_STORAGE_ROOT`` export and Path-based local helpers.
"""

from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse

from services.payroll.storage.config import PROJECT_ROOT, local_storage_root

PAYSLIP_STORAGE_ROOT = local_storage_root()


def resolve_stored_payslip_pdf(payslip, unavailable_detail: str = "Payslip PDF is unavailable") -> Path:
    """Return a local filesystem Path for a local payslip PDF.

    Prefer ``serve_payslip_pdf`` or ``verify_payslip_document_available`` for
    callers that must support Google Drive as well.
    """
    from services.payroll.payslip_documents import load_payslip_document

    document = load_payslip_document(payslip, unavailable_detail=unavailable_detail)
    if document.path:
        return Path(document.path)
    raise HTTPException(status_code=409, detail=unavailable_detail)


def private_pdf_response(path: Path, *, filename: str | None = None) -> FileResponse:
    """Serve sensitive payroll documents without allowing browser/proxy caching."""
    return FileResponse(
        path=str(path),
        filename=filename or path.name,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store, private, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Content-Type-Options": "nosniff",
        },
    )
