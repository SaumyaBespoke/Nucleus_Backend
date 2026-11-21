"""Google Drive payslip document storage.

Folder layout under the configured root folder id:

    {year}/{employee_code}/{pay_period}_{payslip_code}.pdf

Files stay private to the service account / shared drive. No public ACLs.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Optional

from services.payroll.storage import config as storage_config
from services.payroll.storage.config import drive_credentials_path, drive_folder_id
from services.payroll.storage.types import (
    PROVIDER_GOOGLE_DRIVE,
    PayslipDocumentStorageError,
    ResolvedPayslipDocument,
    StoredPayslipDocument,
)

logger = logging.getLogger(__name__)

_PDF_MIME = "application/pdf"
_FOLDER_MIME = "application/vnd.google-apps.folder"
_WRITE_SCOPE = "https://www.googleapis.com/auth/drive"


class GoogleDrivePayslipDocumentStore:
    """Upload, resolve, verify, and delete payslip PDFs in Google Drive."""

    provider = PROVIDER_GOOGLE_DRIVE

    def __init__(self, gateway=None, *, root_folder_id: str | None = None):
        self._gateway = gateway
        self._root_folder_id = root_folder_id
        self._folder_cache: dict[tuple[str, str], str] = {}

    @property
    def gateway(self):
        if self._gateway is None:
            self._gateway = drive_gateway_from_environment()
        return self._gateway

    @property
    def root_folder_id(self) -> str:
        if self._root_folder_id is None:
            self._root_folder_id = drive_folder_id()
        return self._root_folder_id

    def upload_from_path(
        self,
        local_path: str | Path,
        *,
        year: str,
        employee_code: str,
        pay_period: str,
        payslip_code: str,
    ) -> StoredPayslipDocument:
        path = Path(local_path)
        if not path.is_absolute():
            path = storage_config.PROJECT_ROOT / path
        path = path.resolve()
        if not path.is_file():
            raise PayslipDocumentStorageError("Generated payslip PDF is unavailable")
        try:
            with path.open("rb") as handle:
                content = handle.read()
        except OSError as exc:
            raise PayslipDocumentStorageError("Generated payslip PDF is unavailable") from exc
        if not content.startswith(b"%PDF-"):
            raise PayslipDocumentStorageError("Generated payslip PDF is unavailable")

        year_folder = self._ensure_child_folder(self.root_folder_id, year)
        employee_folder = self._ensure_child_folder(year_folder, str(employee_code))
        # Deterministic name: retry for the same payslip_code updates the same object.
        filename = f"{pay_period}_{payslip_code}.pdf"
        try:
            file_id = self.gateway.upload_or_replace_pdf(
                parent_id=employee_folder,
                filename=filename,
                content=content,
            )
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            logger.warning("payslip Drive upload failed", exc_info=False)
            raise PayslipDocumentStorageError("Payslip PDF could not be stored") from exc
        stored = StoredPayslipDocument(
            provider=PROVIDER_GOOGLE_DRIVE,
            drive_file_id=file_id,
        )
        if not self.exists(stored):
            try:
                self.delete(stored)
            except Exception:
                logger.warning(
                    "payslip Drive cleanup after failed verify file_id=%s",
                    (file_id or "")[:64],
                    exc_info=False,
                )
            raise PayslipDocumentStorageError("Payslip PDF could not be verified after upload")
        return stored

    def exists(self, stored: StoredPayslipDocument) -> bool:
        if not stored.drive_file_id:
            return False
        try:
            return self.gateway.file_exists(stored.drive_file_id)
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc

    def resolve(self, stored: StoredPayslipDocument, *, filename: str) -> ResolvedPayslipDocument:
        if not stored.drive_file_id:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        try:
            content = self.gateway.download_pdf(stored.drive_file_id)
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc
        if not content.startswith(b"%PDF-"):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        return ResolvedPayslipDocument(filename=filename, content=content)

    def delete(self, stored: StoredPayslipDocument) -> None:
        if not stored.drive_file_id:
            return
        try:
            self.gateway.delete_file(stored.drive_file_id)
        except Exception:
            logger.warning(
                "payslip Drive delete failed file_id=%s",
                stored.drive_file_id[:64],
                exc_info=False,
            )
            raise

    def _ensure_child_folder(self, parent_id: str, name: str) -> str:
        key = (parent_id, name)
        cached = self._folder_cache.get(key)
        if cached:
            return cached
        try:
            existing = self.gateway.find_child_folder(parent_id, name)
            if existing:
                self._folder_cache[key] = existing
                return existing
            created = self.gateway.create_folder(parent_id, name)
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc
        self._folder_cache[key] = created
        return created


def drive_gateway_from_environment():
    """Build a write-capable Drive client from payslip-specific env vars."""
    credentials_path = drive_credentials_path()
    folder_id = drive_folder_id()
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise PayslipDocumentStorageError(
            "Google Drive client libraries are not installed"
        ) from exc
    credentials = service_account.Credentials.from_service_account_file(
        credentials_path,
        scopes=[_WRITE_SCOPE],
    )
    client = build("drive", "v3", credentials=credentials, cache_discovery=False)
    return GoogleDrivePayslipGateway(client, folder_id)


class GoogleDrivePayslipGateway:
    """Thin Drive v3 wrapper used by the payslip document store."""

    def __init__(self, client, root_folder_id: str):
        self._client = client
        self.root_folder_id = root_folder_id

    def find_child_folder(self, parent_id: str, name: str) -> Optional[str]:
        safe_name = name.replace("'", "\\'")
        query = (
            f"'{parent_id}' in parents and name = '{safe_name}' "
            f"and mimeType = '{_FOLDER_MIME}' and trashed = false"
        )
        try:
            response = (
                self._client.files()
                .list(
                    q=query,
                    fields="files(id, name)",
                    pageSize=10,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
        files = response.get("files") or []
        if not files:
            return None
        return files[0].get("id")

    def create_folder(self, parent_id: str, name: str) -> str:
        try:
            created = (
                self._client.files()
                .create(
                    body={
                        "name": name,
                        "mimeType": _FOLDER_MIME,
                        "parents": [parent_id],
                    },
                    fields="id",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
        folder_id = created.get("id")
        if not folder_id:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable")
        return folder_id

    def find_child_file(self, parent_id: str, name: str) -> Optional[str]:
        safe_name = name.replace("'", "\\'")
        query = (
            f"'{parent_id}' in parents and name = '{safe_name}' "
            f"and mimeType = '{_PDF_MIME}' and trashed = false"
        )
        try:
            response = (
                self._client.files()
                .list(
                    q=query,
                    fields="files(id, name)",
                    pageSize=10,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    orderBy="createdTime asc",
                )
                .execute()
            )
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
        files = response.get("files") or []
        if not files:
            return None
        return files[0].get("id")

    def upload_or_replace_pdf(self, *, parent_id: str, filename: str, content: bytes) -> str:
        """Create or update the PDF for a deterministic payslip filename.

        Google Drive allows duplicate names; retries reuse the oldest matching
        file in the employee folder instead of creating another object.
        """
        existing_id = self.find_child_file(parent_id, filename)
        if existing_id:
            return self.update_pdf(existing_id, content)
        return self.upload_pdf(parent_id=parent_id, filename=filename, content=content)

    def update_pdf(self, file_id: str, content: bytes) -> str:
        from googleapiclient.http import MediaIoBaseUpload

        media = MediaIoBaseUpload(io.BytesIO(content), mimetype=_PDF_MIME, resumable=False)
        try:
            updated = (
                self._client.files()
                .update(
                    fileId=file_id,
                    media_body=media,
                    fields="id",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF could not be stored") from exc
        return updated.get("id") or file_id

    def upload_pdf(self, *, parent_id: str, filename: str, content: bytes) -> str:
        from googleapiclient.http import MediaIoBaseUpload

        media = MediaIoBaseUpload(io.BytesIO(content), mimetype=_PDF_MIME, resumable=False)
        try:
            created = (
                self._client.files()
                .create(
                    body={
                        "name": filename,
                        "parents": [parent_id],
                        "mimeType": _PDF_MIME,
                    },
                    media_body=media,
                    fields="id",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF could not be stored") from exc
        file_id = created.get("id")
        if not file_id:
            raise PayslipDocumentStorageError("Payslip PDF could not be stored")
        return file_id

    def file_exists(self, file_id: str) -> bool:
        try:
            metadata = (
                self._client.files()
                .get(
                    fileId=file_id,
                    fields="id, mimeType, trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
        if metadata.get("trashed") is True:
            return False
        return (metadata.get("mimeType") or "") == _PDF_MIME

    def download_pdf(self, file_id: str) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        if not self.file_exists(file_id):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        try:
            request = self._client.files().get_media(fileId=file_id)
            buffer = io.BytesIO()
            downloader = MediaIoBaseDownload(buffer, request)
            finished = False
            while not finished:
                _, finished = downloader.next_chunk()
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
        return buffer.getvalue()

    def delete_file(self, file_id: str) -> None:
        """Move a payslip PDF to trash (Shared Drive–compatible cleanup).

        Service accounts on Shared Drives often have ``canTrash=true`` but
        ``canDelete=false``, so permanent ``files().delete()`` fails. Trashing
        removes the object from active folder listings used by upload/exists.
        """
        try:
            self._client.files().update(
                fileId=file_id,
                body={"trashed": True},
                supportsAllDrives=True,
            ).execute()
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
