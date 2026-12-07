"""Read finalized PDFs from the private payslip bucket."""

import os

from services.payroll.storage.types import (
    PROVIDER_S3,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
    ResolvedPayslipDocument,
    StoredPayslipDocument,
)


class S3PayslipDocumentStore:
    provider = PROVIDER_S3

    def _request(self, stored: StoredPayslipDocument, operation: str):
        bucket = os.getenv("PAYSLIP_S3_BUCKET", "").strip()
        if not bucket:
            raise PayslipDocumentStorageConfigError("PAYSLIP_S3_BUCKET is required")
        if not stored.s3_object_key:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")

        try:
            import boto3
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError as exc:
            raise PayslipDocumentStorageConfigError("S3 client is unavailable") from exc

        try:
            client = boto3.client("s3", region_name=os.getenv("PAYSLIP_S3_REGION") or None)
            return getattr(client, operation)(Bucket=bucket, Key=stored.s3_object_key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"NoSuchKey", "NotFound", "404"}:
                return None
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc
        except BotoCoreError as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc

    def exists(self, stored: StoredPayslipDocument) -> bool:
        return self._request(stored, "head_object") is not None

    def resolve(self, stored: StoredPayslipDocument, *, filename: str) -> ResolvedPayslipDocument:
        result = self._request(stored, "get_object")
        if result is None:
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        max_bytes = 20 * 1024 * 1024
        try:
            with result["Body"] as body:
                content = body.read(max_bytes + 1)
        except Exception as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc
        if len(content) > max_bytes or not content.startswith(b"%PDF-"):
            raise PayslipDocumentStorageError("Payslip PDF is unavailable")
        return ResolvedPayslipDocument(filename=filename, content=content)
