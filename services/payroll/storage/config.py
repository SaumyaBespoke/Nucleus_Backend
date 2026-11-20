"""Payslip document storage configuration.

HR policy Drive settings stay in ``GOOGLE_DRIVE_POLICY_*``. Payslip storage
uses the dedicated ``PAYSLIP_GOOGLE_DRIVE_*`` variables below.
"""

from __future__ import annotations

import os
from pathlib import Path

from services.payroll.storage.types import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_LOCAL,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    SUPPORTED_PROVIDERS,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

PROVIDER_ENV = "PAYSLIP_STORAGE_PROVIDER"
LOCAL_ROOT_ENV = "PAYSLIP_STORAGE_ROOT"
DRIVE_FOLDER_ENV = "PAYSLIP_GOOGLE_DRIVE_FOLDER_ID"
DRIVE_CREDENTIALS_ENV = "PAYSLIP_GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE"


def configured_provider() -> str:
    """Return the configured storage provider. Default remains local."""
    value = os.getenv(PROVIDER_ENV, PROVIDER_LOCAL).strip().lower() or PROVIDER_LOCAL
    if value not in SUPPORTED_PROVIDERS:
        raise PayslipDocumentStorageConfigError(
            f"{PROVIDER_ENV} must be one of: {', '.join(sorted(SUPPORTED_PROVIDERS))}"
        )
    return value


def local_storage_root() -> Path:
    configured = Path(os.getenv(LOCAL_ROOT_ENV, "payslips/output"))
    root = configured if configured.is_absolute() else PROJECT_ROOT / configured
    return root.resolve()


def drive_folder_id() -> str:
    folder_id = os.getenv(DRIVE_FOLDER_ENV, "").strip()
    if not folder_id:
        raise PayslipDocumentStorageConfigError(
            f"{DRIVE_FOLDER_ENV} is required to resolve Google Drive payslip documents"
        )
    return folder_id


def drive_credentials_path() -> str:
    path = os.getenv(DRIVE_CREDENTIALS_ENV, "").strip()
    if not path:
        raise PayslipDocumentStorageConfigError(
            f"{DRIVE_CREDENTIALS_ENV} is required to resolve Google Drive payslip documents"
        )
    if not os.path.isfile(path):
        raise PayslipDocumentStorageConfigError(
            f"{DRIVE_CREDENTIALS_ENV} does not name a readable credentials file"
        )
    return path
