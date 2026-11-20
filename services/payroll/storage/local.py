"""Local filesystem payslip document storage."""

from __future__ import annotations

from pathlib import Path

from services.payroll.storage import config as storage_config
from services.payroll.storage.types import (
    PROVIDER_LOCAL,
    PayslipDocumentStorageError,
    ResolvedPayslipDocument,
    StoredPayslipDocument,
)


class LocalPayslipDocumentStore:
    """Store payslip PDFs under ``PAYSLIP_STORAGE_ROOT``."""

    provider = PROVIDER_LOCAL

    def __init__(self, root: Path | None = None):
        self.root = (root or storage_config.local_storage_root()).resolve()

    def _resolve_path(self, relative_or_absolute: str) -> Path:
        path = Path(relative_or_absolute)
        if path.is_absolute():
            return path.resolve()
        return (storage_config.PROJECT_ROOT / path).resolve()

    def verify_local_path(self, relative_or_absolute: str) -> Path:
        resolved = self._resolve_path(relative_or_absolute)
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable") from exc
        if resolved.suffix.lower() != ".pdf" or not resolved.is_file():
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        try:
            with resolved.open("rb") as handle:
                if handle.read(5) != b"%PDF-":
                    raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        except OSError as exc:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable") from exc
        return resolved

    def exists(self, stored: StoredPayslipDocument) -> bool:
        if not stored.local_path:
            return False
        try:
            self.verify_local_path(stored.local_path)
            return True
        except PayslipDocumentStorageError:
            return False

    def resolve(self, stored: StoredPayslipDocument, *, filename: str) -> ResolvedPayslipDocument:
        if not stored.local_path:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        path = self.verify_local_path(stored.local_path)
        return ResolvedPayslipDocument(filename=filename, path=str(path))

    def delete(self, stored: StoredPayslipDocument) -> None:
        if not stored.local_path:
            return
        resolved = self._resolve_path(stored.local_path)
        try:
            resolved.relative_to(self.root)
            resolved.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass
