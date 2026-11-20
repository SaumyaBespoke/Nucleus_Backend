import os
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse


# This module lives in services/payroll; the repository root is two levels up.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
_configured_storage_root = Path(os.getenv("PAYSLIP_STORAGE_ROOT", "payslips/output"))
PAYSLIP_STORAGE_ROOT = (
    _configured_storage_root
    if _configured_storage_root.is_absolute()
    else PROJECT_ROOT / _configured_storage_root
).resolve()


def resolve_stored_payslip_pdf(payslip, unavailable_detail: str = "Payslip PDF is unavailable") -> Path:
    """Return a private, minimally validated payslip PDF or raise a safe error."""
    if not payslip.payslip_file_path:
        raise HTTPException(status_code=409, detail=unavailable_detail)

    requested = Path(payslip.payslip_file_path)
    resolved = requested.resolve() if requested.is_absolute() else (PROJECT_ROOT / requested).resolve()
    try:
        resolved.relative_to(PAYSLIP_STORAGE_ROOT)
    except ValueError:
        raise HTTPException(status_code=409, detail=unavailable_detail)

    if resolved.suffix.lower() != ".pdf" or not resolved.is_file():
        raise HTTPException(status_code=409, detail=unavailable_detail)

    try:
        with resolved.open("rb") as payslip_file:
            if payslip_file.read(5) != b"%PDF-":
                raise HTTPException(status_code=409, detail=unavailable_detail)
    except OSError:
        raise HTTPException(status_code=409, detail=unavailable_detail)

    return resolved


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
