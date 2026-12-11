"""Shared payslip document storage types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


PROVIDER_GOOGLE_DRIVE = "google_drive"
PROVIDER_S3 = "s3"


class PayslipDocumentStorageError(Exception):
    """Safe storage failure. Callers map this to HTTP without leaking internals."""


class PayslipDocumentStorageConfigError(PayslipDocumentStorageError):
    """Missing or invalid storage configuration (credentials, folder, provider)."""


@dataclass(frozen=True)
class StoredPayslipDocument:
    """Private cloud locator attached to a payslip."""

    provider: str
    drive_file_id: Optional[str] = None
    s3_object_key: Optional[str] = None
    s3_version_id: Optional[str] = None
    drive_sha256: Optional[str] = None


@dataclass(frozen=True)
class ResolvedPayslipDocument:
    """Private PDF ready for download."""

    filename: str
    content: bytes
