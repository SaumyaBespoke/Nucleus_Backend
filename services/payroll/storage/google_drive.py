"""Read payslip PDFs by file ID from private Google Drive storage."""

import io
import re
from hashlib import sha256

from services.payroll.storage.config import drive_credentials_path, drive_folder_id
from services.payroll.storage.types import (
    PROVIDER_GOOGLE_DRIVE,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    ResolvedPayslipDocument,
    StoredPayslipDocument,
)

_PDF_MIME = "application/pdf"
_READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"


class GoogleDrivePayslipDocumentStore:
    provider = PROVIDER_GOOGLE_DRIVE

    def __init__(self, gateway):
        self._gateway = gateway

    def exists(self, stored: StoredPayslipDocument) -> bool:
        if not stored.drive_file_id:
            return False
        try:
            return self._gateway.file_exists(stored.drive_file_id)
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc

    def resolve(self, stored: StoredPayslipDocument, *, filename: str) -> ResolvedPayslipDocument:
        if not stored.drive_file_id:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        try:
            if stored.drive_sha256:
                content = self._gateway.download_registered_pdf(stored.drive_file_id, stored.drive_sha256)
            else:
                content = self._gateway.download_pdf(stored.drive_file_id)
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc
        if not content.startswith(b"%PDF-"):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        return ResolvedPayslipDocument(filename=filename, content=content)

def drive_gateway_from_environment():
    drive_folder_id()
    credentials_path = drive_credentials_path()
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        credentials = service_account.Credentials.from_service_account_file(
            credentials_path, scopes=[_READ_SCOPE]
        )
        client = build("drive", "v3", credentials=credentials, cache_discovery=False)
    except Exception as exc:
        raise PayslipDocumentStorageConfigError("Google Drive payslip credentials could not be loaded") from exc
    return GoogleDrivePayslipGateway(client)


class GoogleDrivePayslipGateway:
    def __init__(self, client):
        self._client = client

    def file_exists(self, file_id: str) -> bool:
        try:
            metadata = (
                self._client.files()
                .get(
                    fileId=file_id,
                    fields="id, mimeType, trashed, capabilities(canDownload)",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            if getattr(getattr(exc, "resp", None), "status", None) == 404:
                return False
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
        if metadata.get("trashed") is True or metadata.get("capabilities", {}).get("canDownload") is False:
            return False
        return (metadata.get("mimeType") or "") == _PDF_MIME

    def _file_metadata(self, file_id: str) -> dict:
        return self._client.files().get(
            fileId=file_id, supportsAllDrives=True,
            fields="parents,sha256Checksum,size,mimeType,trashed,properties,capabilities(canDownload)",
        ).execute()

    def verify_payroll_document(self, file_id: str, expected: dict[str, str]) -> str | None:
        try:
            file = self._file_metadata(file_id)
            checksum = file.get("sha256Checksum") or ""
            if (
                not self._is_downloadable_in_payroll_folder(file)
                or file.get("mimeType") != _PDF_MIME
                or not 0 < int(file.get("size") or 0) <= 20 * 1024 * 1024
                or not re.fullmatch(r"[a-fA-F0-9]{64}", checksum)
                or any((file.get("properties") or {}).get(key) != value for key, value in expected.items())
            ):
                return None
            return checksum.lower()
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            if getattr(getattr(exc, "resp", None), "status", None) == 404:
                return None
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc

    @staticmethod
    def _is_downloadable_in_payroll_folder(file: dict) -> bool:
        return (
            file.get("trashed") is not True
            and file.get("capabilities", {}).get("canDownload") is True
            and drive_folder_id() in (file.get("parents") or [])
        )

    def download_registered_pdf(self, file_id: str, expected_checksum: str) -> bytes:
        try:
            if not self._is_downloadable_in_payroll_folder(self._file_metadata(file_id)):
                raise PayslipDocumentStorageError("Payslip PDF is unavailable")
            request = self._client.files().get_media(fileId=file_id, supportsAllDrives=True)
            content = self._download(request)
            if sha256(content).hexdigest() != expected_checksum:
                raise PayslipDocumentStorageError("Payslip PDF is unavailable")
            return content
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            if getattr(getattr(exc, "resp", None), "status", None) == 404:
                raise PayslipDocumentStorageError("Payslip PDF is unavailable") from exc
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc

    @staticmethod
    def _download(request) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        finished = False
        while not finished:
            _, finished = downloader.next_chunk()
            if buffer.tell() > 20 * 1024 * 1024:
                raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        return buffer.getvalue()

    def download_pdf(self, file_id: str) -> bytes:
        if not self.file_exists(file_id):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        try:
            request = self._client.files().get_media(fileId=file_id, supportsAllDrives=True)
            return self._download(request)
        except PayslipDocumentStorageError:
            raise
        except Exception as exc:
            raise PayslipDocumentStorageError(
                "Payslip PDF storage is temporarily unavailable"
            ) from exc
