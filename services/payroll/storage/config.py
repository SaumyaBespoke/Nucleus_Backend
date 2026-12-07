"""Payslip document storage configuration.

HR policy Drive settings stay in ``GOOGLE_DRIVE_POLICY_*``. Payslip storage
uses the dedicated ``PAYSLIP_GOOGLE_DRIVE_*`` variables below.
"""

from __future__ import annotations

import os
from services.payroll.storage.types import PayslipDocumentStorageConfigError

DRIVE_FOLDER_ENV = "PAYSLIP_GOOGLE_DRIVE_FOLDER_ID"
DRIVE_CREDENTIALS_ENV = "PAYSLIP_GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE"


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
