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
            params = {"Bucket": bucket, "Key": stored.s3_object_key}
            if stored.s3_version_id:
                params["VersionId"] = stored.s3_version_id
            return getattr(client, operation)(**params)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"NoSuchKey", "NoSuchVersion", "NotFound", "404"}:
                return None
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc
        except BotoCoreError as exc:
            raise PayslipDocumentStorageError("Payslip PDF storage is temporarily unavailable") from exc

    def view_url(self, stored: StoredPayslipDocument, *, filename: str) -> str:
        """A short-lived pre-signed link that opens the PDF in the browser.

        Signed locally (no network call); valid for PAYSLIP_VIEW_URL_SECONDS
        (default 900). Only ever issued after the owner check.
        """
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
            seconds = max(60, min(3600, int(os.getenv("PAYSLIP_VIEW_URL_SECONDS", "900"))))
        except ValueError:
            seconds = 900
        try:
            client = boto3.client("s3", region_name=os.getenv("PAYSLIP_S3_REGION") or None)
            return client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": bucket,
                    "Key": stored.s3_object_key,
                    **({"VersionId": stored.s3_version_id} if stored.s3_version_id else {}),
                    "ResponseContentType": "application/pdf",
                    "ResponseContentDisposition": f'inline; filename="{filename}"',
                },
                ExpiresIn=seconds,
            )
        except (BotoCoreError, ClientError) as exc:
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
