"""Google Drive adapter for document storage.

Uploads go to ``GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID`` (a folder in a Shared
Drive: service accounts cannot own files in a personal My Drive). The service
account file comes from ``GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE``. The client uses the
``drive.file`` scope, so it can only touch files this application created.
"""

from __future__ import annotations

import io

from services.document_storage.base import (
    PROVIDER_GOOGLE_DRIVE,
    DocumentNotFound,
    DocumentStorage,
    DocumentStorageConfigError,
    DocumentStorageError,
    StoredDocument,
    sha256_hex,
)

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
_FIELDS = "id, name, mimeType, size, modifiedTime, trashed, appProperties"


def build_drive_client(credentials_path: str):
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise DocumentStorageConfigError("Google Drive client libraries are not installed") from exc
    credentials = service_account.Credentials.from_service_account_file(credentials_path, scopes=[DRIVE_FILE_SCOPE])
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _is_not_found(exc: Exception) -> bool:
    status = getattr(getattr(exc, "resp", None), "status", None)
    return str(status) == "404"


class GoogleDriveDocumentStorage(DocumentStorage):
    provider = PROVIDER_GOOGLE_DRIVE

    def __init__(self, *, folder_id: str = "", client=None, credentials_path: str | None = None):
        self.folder_id = folder_id
        self._client = client
        self._credentials_path = credentials_path

    @property
    def client(self):
        if self._client is None:
            self._client = build_drive_client(self._credentials_path or "")
        return self._client

    def _describe(self, item: dict) -> StoredDocument:
        size = item.get("size")
        return StoredDocument(
            provider=self.provider,
            object_id=item["id"],
            file_name=item.get("name") or "",
            mime_type=item.get("mimeType") or "",
            size=int(size) if size not in (None, "") else None,
            checksum_sha256=(item.get("appProperties") or {}).get("sha256"),
            modified_at=item.get("modifiedTime"),
        )

    def upload(self, *, file_name: str, mime_type: str, content: bytes) -> StoredDocument:
        if not self.folder_id:
            raise DocumentStorageConfigError("Google Drive upload folder is not configured")
        try:
            from googleapiclient.http import MediaIoBaseUpload

            media = MediaIoBaseUpload(io.BytesIO(content), mimetype=mime_type, resumable=False)
            item = (
                self.client.files()
                .create(
                    body={
                        "name": file_name,
                        "parents": [self.folder_id],
                        "mimeType": mime_type,
                        "appProperties": {"sha256": sha256_hex(content), "source": "nucleus-hr-policy"},
                    },
                    media_body=media,
                    fields=_FIELDS,
                    supportsAllDrives=True,
                )
                .execute()
            )
        except DocumentStorageError:
            raise
        except Exception as exc:
            raise DocumentStorageError("Google Drive upload failed") from exc
        return self._describe(item)

    def _get(self, object_id: str) -> dict:
        try:
            item = self.client.files().get(fileId=object_id, fields=_FIELDS, supportsAllDrives=True).execute()
        except DocumentStorageError:
            raise
        except Exception as exc:
            if _is_not_found(exc):
                raise DocumentNotFound("document does not exist") from exc
            raise DocumentStorageError("Google Drive request failed") from exc
        if item.get("trashed") is True:
            raise DocumentNotFound("document does not exist")
        return item

    def download(self, object_id: str) -> bytes:
        self._get(object_id)
        try:
            # One request: policy files are capped at 15 MB.
            content = self.client.files().get_media(fileId=object_id, supportsAllDrives=True).execute()
        except Exception as exc:
            if _is_not_found(exc):
                raise DocumentNotFound("document does not exist") from exc
            raise DocumentStorageError("Google Drive download failed") from exc
        return bytes(content)

    def exists(self, object_id: str) -> bool:
        try:
            self._get(object_id)
            return True
        except DocumentNotFound:
            return False

    def metadata(self, object_id: str) -> StoredDocument:
        return self._describe(self._get(object_id))

    def delete(self, object_id: str) -> None:
        """Move to the Drive trash (recoverable), never a permanent delete."""
        try:
            self.client.files().update(fileId=object_id, body={"trashed": True}, supportsAllDrives=True).execute()
        except Exception as exc:
            if _is_not_found(exc):
                return
            raise DocumentStorageError("Google Drive delete failed") from exc
