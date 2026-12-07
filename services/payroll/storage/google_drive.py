"""Read payslip PDFs by file ID from private Google Drive storage."""

import io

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

    def download_pdf(self, file_id: str) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        if not self.file_exists(file_id):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        try:
            request = self._client.files().get_media(fileId=file_id, supportsAllDrives=True)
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
