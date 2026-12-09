"""Choose and build a document storage provider from the environment.

Settings (all optional; missing S3 settings never affect Google Drive):

* ``DOCUMENT_STORAGE_PROVIDER``            default provider for uploads (``google_drive``)
* ``GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID``  Shared Drive folder for uploaded policies
* ``GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE``     service account file (shared with policy sync)
* ``AWS_S3_ENABLED``                        ``true`` to offer AWS S3
* ``AWS_REGION``                            e.g. ``ap-south-1``
* ``AWS_S3_BUCKET``                         private bucket name
* ``AWS_S3_POLICY_PREFIX``                  key prefix (default ``hr-policies/``)
* ``AWS_S3_KMS_KEY_ID``                     optional KMS key; SSE-S3 otherwise

A provider counts as configured only when every setting it needs is present.
No network call is made to decide this.
"""

from __future__ import annotations

import os

from services.document_storage.base import (
    CLOUD_PROVIDERS,
    PROVIDER_DATABASE,
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_LABELS,
    PROVIDER_S3,
    DocumentNotFound,
    DocumentStorage,
    DocumentStorageConfigError,
    DocumentStorageError,
    StoredDocument,
    sha256_hex,
)

DEFAULT_PROVIDER_ENV = "DOCUMENT_STORAGE_PROVIDER"
DRIVE_UPLOAD_FOLDER_ENV = "GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID"
DRIVE_CREDENTIALS_ENV = "GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE"

__all__ = [
    "CLOUD_PROVIDERS", "PROVIDER_DATABASE", "PROVIDER_GOOGLE_DRIVE", "PROVIDER_LABELS", "PROVIDER_S3",
    "DocumentNotFound", "DocumentStorage", "DocumentStorageConfigError", "DocumentStorageError",
    "StoredDocument", "sha256_hex", "configured_providers", "default_provider", "get_document_storage",
]


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def _s3_enabled() -> bool:
    return _env("AWS_S3_ENABLED").lower() in {"1", "true", "yes", "on"}


def _missing(provider: str, *, for_upload: bool = True) -> str | None:
    """Why ``provider`` cannot be used, or None when it is configured.

    Reading an existing document needs only credentials and its location:
    a document stays readable after uploads to its provider are turned off.
    """
    if provider == PROVIDER_GOOGLE_DRIVE:
        if for_upload and not _env(DRIVE_UPLOAD_FOLDER_ENV):
            return f"{DRIVE_UPLOAD_FOLDER_ENV} is not set"
        path = _env(DRIVE_CREDENTIALS_ENV)
        if not path or not os.path.isfile(path):
            return f"{DRIVE_CREDENTIALS_ENV} does not name a readable credentials file"
        return None
    if provider == PROVIDER_S3:
        if for_upload and not _s3_enabled():
            return "AWS_S3_ENABLED is not true"
        if not _env("AWS_S3_BUCKET"):
            return "AWS_S3_BUCKET is not set"
        if not _env("AWS_REGION"):
            return "AWS_REGION is not set"
        return None
    return f"unknown storage provider {provider!r}"


def configured_providers() -> list[str]:
    """Cloud providers an HR Admin may upload to right now, default first."""
    ready = [p for p in CLOUD_PROVIDERS if _missing(p) is None]
    preferred = _env(DEFAULT_PROVIDER_ENV) or PROVIDER_GOOGLE_DRIVE
    return sorted(ready, key=lambda p: p != preferred)


def default_provider() -> str:
    """``DOCUMENT_STORAGE_PROVIDER`` (Google Drive unless changed) when it is configured.

    When no cloud provider is configured the file is kept in the Nucleus
    database, exactly as before cloud storage existed.
    """
    preferred = _env(DEFAULT_PROVIDER_ENV) or PROVIDER_GOOGLE_DRIVE
    return preferred if preferred in CLOUD_PROVIDERS and _missing(preferred) is None else PROVIDER_DATABASE


def get_document_storage(provider: str, *, for_upload: bool = True) -> DocumentStorage:
    """The adapter for ``provider``. Raises DocumentStorageConfigError when unusable.

    ``for_upload=False`` is for reading a document already recorded with this provider.
    """
    reason = _missing(provider, for_upload=for_upload)
    if reason is not None:
        raise DocumentStorageConfigError(f"{PROVIDER_LABELS.get(provider, provider)} is not configured: {reason}")
    if provider == PROVIDER_GOOGLE_DRIVE:
        from services.document_storage.google_drive import GoogleDriveDocumentStorage

        return GoogleDriveDocumentStorage(folder_id=_env(DRIVE_UPLOAD_FOLDER_ENV), credentials_path=_env(DRIVE_CREDENTIALS_ENV))
    from services.document_storage.s3 import S3DocumentStorage

    return S3DocumentStorage(
        bucket=_env("AWS_S3_BUCKET"),
        region=_env("AWS_REGION"),
        prefix=_env("AWS_S3_POLICY_PREFIX") or "hr-policies/",
        kms_key_id=_env("AWS_S3_KMS_KEY_ID") or None,
    )
