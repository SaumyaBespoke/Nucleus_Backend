"""Shared payslip document storage types."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


PROVIDER_LOCAL = "local"
PROVIDER_GOOGLE_DRIVE = "google_drive"
SUPPORTED_PROVIDERS = frozenset({PROVIDER_LOCAL, PROVIDER_GOOGLE_DRIVE})


class PayslipDocumentStorageError(Exception):
    """Safe storage failure. Callers map this to HTTP without leaking internals."""


class PayslipDocumentStorageConfigError(PayslipDocumentStorageError):
    """Missing or invalid storage configuration (credentials, folder, provider)."""


@dataclass(frozen=True)
class StoredPayslipDocument:
    """Locator recorded after a successful store. Used for rollback cleanup."""

    provider: str
    local_path: Optional[str] = None
    drive_file_id: Optional[str] = None


@dataclass(frozen=True)
class ResolvedPayslipDocument:
    """Private PDF bytes or a local path ready for download."""

    filename: str
    path: Optional[str] = None
    content: Optional[bytes] = None
