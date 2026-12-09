"""AWS S3 adapter for document storage.

Credentials come from the standard AWS chain (an IAM role in production; the
``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY`` environment variables or an AWS
profile for local development). Nothing is hard-coded.

Objects are private: uploads set no ACL, are encrypted at rest (SSE-S3 by
default, SSE-KMS when ``AWS_S3_KMS_KEY_ID`` is set) and are only ever read
through the authenticated Nucleus backend. No pre-signed or public URL is made.
"""

from __future__ import annotations

import re
import uuid

from services.document_storage.base import (
    PROVIDER_S3,
    DocumentNotFound,
    DocumentStorage,
    DocumentStorageConfigError,
    DocumentStorageError,
    StoredDocument,
    sha256_hex,
)

_NOT_FOUND = {"NoSuchKey", "NotFound", "404"}
_UNSAFE_KEY_CHARS = re.compile(r"[^A-Za-z0-9._ -]+")


def _client_errors():
    from botocore.exceptions import BotoCoreError, ClientError

    return BotoCoreError, ClientError


class S3DocumentStorage(DocumentStorage):
    provider = PROVIDER_S3

    def __init__(self, *, bucket: str, region: str | None = None, prefix: str = "hr-policies/",
                 kms_key_id: str | None = None, client=None):
        if not bucket:
            raise DocumentStorageConfigError("AWS S3 bucket is not configured")
        self.bucket = bucket
        self.region = region or None
        self.prefix = prefix if not prefix or prefix.endswith("/") else f"{prefix}/"
        self.kms_key_id = kms_key_id or None
        self._client = client

    @property
    def client(self):
        if self._client is None:
            try:
                import boto3
            except ImportError as exc:  # pragma: no cover - boto3 is in requirements
                raise DocumentStorageConfigError("The AWS SDK (boto3) is not installed") from exc
            self._client = boto3.client("s3", region_name=self.region)
        return self._client

    def _call(self, operation: str, **params):
        BotoCoreError, ClientError = _client_errors()
        try:
            return getattr(self.client, operation)(Bucket=self.bucket, **params)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _NOT_FOUND:
                raise DocumentNotFound("document does not exist") from exc
            raise DocumentStorageError(f"AWS S3 {operation} failed") from exc
        except BotoCoreError as exc:
            raise DocumentStorageError(f"AWS S3 {operation} failed") from exc

    def object_key(self, file_name: str) -> str:
        """A new, unique key per upload, so an existing object is never overwritten."""
        safe = _UNSAFE_KEY_CHARS.sub("_", file_name).strip(" ._") or "document"
        return f"{self.prefix}{uuid.uuid4()}/{safe[:150]}"

    def upload(self, *, file_name: str, mime_type: str, content: bytes) -> StoredDocument:
        key = self.object_key(file_name)
        checksum = sha256_hex(content)
        params = {
            "Key": key,
            "Body": content,
            "ContentType": mime_type,
            "Metadata": {"sha256": checksum, "source": "nucleus-hr-policy"},
        }
        if self.kms_key_id:
            params.update(ServerSideEncryption="aws:kms", SSEKMSKeyId=self.kms_key_id)
        else:
            params["ServerSideEncryption"] = "AES256"
        self._call("put_object", **params)
        return StoredDocument(
            provider=self.provider, object_id=key, file_name=file_name, mime_type=mime_type,
            size=len(content), checksum_sha256=checksum,
        )

    def download(self, object_id: str) -> bytes:
        result = self._call("get_object", Key=object_id)
        try:
            with result["Body"] as body:
                return body.read()
        except Exception as exc:
            raise DocumentStorageError("AWS S3 download failed") from exc

    def exists(self, object_id: str) -> bool:
        try:
            self._call("head_object", Key=object_id)
            return True
        except DocumentNotFound:
            return False

    def metadata(self, object_id: str) -> StoredDocument:
        head = self._call("head_object", Key=object_id)
        modified = head.get("LastModified")
        return StoredDocument(
            provider=self.provider,
            object_id=object_id,
            file_name=object_id.rsplit("/", 1)[-1],
            mime_type=head.get("ContentType") or "",
            size=head.get("ContentLength"),
            checksum_sha256=(head.get("Metadata") or {}).get("sha256"),
            modified_at=modified.isoformat() if hasattr(modified, "isoformat") else modified,
        )

    def delete(self, object_id: str) -> None:
        self._call("delete_object", Key=object_id)
