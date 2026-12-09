"""Provider-independent document storage: the interface every adapter implements.

Callers (the HR policy library) talk only to ``DocumentStorage``. Everything that
is specific to Google Drive or AWS S3 lives in that provider's adapter module.
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass

PROVIDER_GOOGLE_DRIVE = "google_drive"
PROVIDER_S3 = "s3"
# Files stored in the Nucleus database itself (every policy version created before
# cloud storage existed, and edited Markdown text). Not a cloud adapter.
PROVIDER_DATABASE = "database"

CLOUD_PROVIDERS = (PROVIDER_GOOGLE_DRIVE, PROVIDER_S3)
PROVIDER_LABELS = {
    PROVIDER_GOOGLE_DRIVE: "Google Drive",
    PROVIDER_S3: "AWS S3",
    PROVIDER_DATABASE: "Nucleus database",
}


class DocumentStorageError(Exception):
    """A storage request failed (network, permissions, provider outage)."""


class DocumentStorageConfigError(DocumentStorageError):
    """The provider is disabled or its settings are incomplete."""


class DocumentNotFound(DocumentStorageError):
    """The object does not exist (or is in the provider's trash)."""


@dataclass(frozen=True)
class StoredDocument:
    """Where a document lives and what the provider reports about it."""

    provider: str
    object_id: str
    file_name: str
    mime_type: str
    size: int | None = None
    checksum_sha256: str | None = None
    modified_at: str | None = None


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


class DocumentStorage(ABC):
    """Upload, download, read, check, describe and delete documents in one provider."""

    provider: str

    @abstractmethod
    def upload(self, *, file_name: str, mime_type: str, content: bytes) -> StoredDocument:
        """Store a new object (never overwrites an existing one) and describe it."""

    @abstractmethod
    def download(self, object_id: str) -> bytes:
        """The object's bytes. Raises DocumentNotFound when it is gone."""

    def read_content(self, object_id: str) -> bytes:
        """The document content for processing; same bytes as ``download``."""
        return self.download(object_id)

    @abstractmethod
    def exists(self, object_id: str) -> bool:
        """True when the object exists and is not trashed."""

    @abstractmethod
    def metadata(self, object_id: str) -> StoredDocument:
        """What the provider reports about the object. Raises DocumentNotFound."""

    @abstractmethod
    def delete(self, object_id: str) -> None:
        """Remove the object (Drive: move to trash). Callers enforce who may delete."""
