"""Payslip document storage backends (local filesystem and Google Drive)."""

from services.payroll.storage.config import (
    DRIVE_CREDENTIALS_ENV,
    DRIVE_FOLDER_ENV,
    LOCAL_ROOT_ENV,
    PROVIDER_ENV,
    PROJECT_ROOT,
    configured_provider,
    local_storage_root,
)
from services.payroll.storage.google_drive import GoogleDrivePayslipDocumentStore
from services.payroll.storage.local import LocalPayslipDocumentStore
from services.payroll.storage.types import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_LOCAL,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    ResolvedPayslipDocument,
    StoredPayslipDocument,
    SUPPORTED_PROVIDERS,
)

__all__ = [
    "DRIVE_CREDENTIALS_ENV",
    "DRIVE_FOLDER_ENV",
    "LOCAL_ROOT_ENV",
    "PROVIDER_ENV",
    "PROJECT_ROOT",
    "PROVIDER_GOOGLE_DRIVE",
    "PROVIDER_LOCAL",
    "PayslipDocumentStorageConfigError",
    "PayslipDocumentStorageError",
    "ResolvedPayslipDocument",
    "StoredPayslipDocument",
    "SUPPORTED_PROVIDERS",
    "GoogleDrivePayslipDocumentStore",
    "LocalPayslipDocumentStore",
    "configured_provider",
    "get_payslip_document_store",
    "local_storage_root",
]


def get_payslip_document_store(*, provider: str | None = None, gateway=None):
    """Return the configured payslip document store.

    ``gateway`` is accepted only for Google Drive tests.
    """
    selected = (provider or configured_provider()).strip().lower()
    if selected == PROVIDER_LOCAL:
        return LocalPayslipDocumentStore()
    if selected == PROVIDER_GOOGLE_DRIVE:
        return GoogleDrivePayslipDocumentStore(gateway=gateway)
    raise PayslipDocumentStorageConfigError(
        f"{PROVIDER_ENV} must be one of: {', '.join(sorted(SUPPORTED_PROVIDERS))}"
    )
