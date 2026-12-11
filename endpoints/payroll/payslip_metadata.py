"""Register finalized payroll PDFs without uploading document bytes."""

import os
from datetime import datetime, timezone
from secrets import compare_digest
from typing import Literal
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from models.payroll.payslips import nc_payslip
from models.user import nc_user
from services.payroll.storage.google_drive import drive_gateway_from_environment
from services.payroll.storage.types import PROVIDER_GOOGLE_DRIVE, PROVIDER_S3, PayslipDocumentStorageError

router = APIRouter()
payroll_bearer = HTTPBearer(auto_error=False)


class PayslipMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    employee_code: int = Field(gt=0, le=2147483647)
    pay_period: str = Field(pattern=r"^[1-9][0-9]{3}-(0[1-9]|1[0-2])$")
    external_payslip_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    storage_provider: Literal["s3", "google_drive"] = "s3"
    s3_version_id: str | None = Field(default=None, min_length=1, max_length=1024, pattern=r"^[!-~]+$")
    drive_file_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")

    @model_validator(mode="after")
    def validate_storage_reference(self):
        if self.storage_provider == PROVIDER_S3:
            if self.s3_version_id in (None, "null") or self.drive_file_id:
                raise ValueError("S3 requires only a non-null S3 version ID")
        elif self.s3_version_id or not self.drive_file_id:
            raise ValueError("Google Drive requires only a Drive file ID")
        return self

    @property
    def ownership_metadata(self) -> dict[str, str]:
        return {
            "employee-code": str(self.employee_code),
            "pay-period": self.pay_period,
            "external-payslip-id": self.external_payslip_id,
        }

    @property
    def object_key(self) -> str:
        return f"payslips/{self.employee_code}/{self.pay_period}/{self.external_payslip_id}.pdf"


class RegisteredPayslip(BaseModel):
    payslip_code: UUID
    pay_period: str
    created: bool


def require_payroll(
    credentials: HTTPAuthorizationCredentials | None = Depends(payroll_bearer),
) -> None:
    token = os.getenv("PAYROLL_PAYSLIP_INGEST_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(503, "Payroll payslip registration is unavailable")
    if credentials is None or not compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(401, "Invalid payroll credentials", headers={"WWW-Authenticate": "Bearer"})


def verify_s3_document(payload: PayslipMetadata) -> None:
    bucket = os.getenv("PAYSLIP_S3_BUCKET", "").strip()
    if not bucket:
        raise HTTPException(503, "Payslip storage is unavailable")
    try:
        client = boto3.client("s3", region_name=os.getenv("PAYSLIP_S3_REGION") or None)
        document = client.head_object(
            Bucket=bucket, Key=payload.object_key, VersionId=payload.s3_version_id
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NoSuchVersion", "NotFound"}:
            raise HTTPException(422, "Payslip document was not found") from exc
        raise HTTPException(503, "Payslip storage is unavailable") from exc
    except BotoCoreError as exc:
        raise HTTPException(503, "Payslip storage is unavailable") from exc

    metadata = document.get("Metadata", {})
    if (
        document.get("VersionId") != payload.s3_version_id
        or document.get("ContentType") != "application/pdf"
        or not 0 < document.get("ContentLength", 0) <= 20 * 1024 * 1024
        or any(metadata.get(key) != value for key, value in payload.ownership_metadata.items())
    ):
        raise HTTPException(422, "S3 document metadata does not match the payslip")


def verify_drive_document(payload: PayslipMetadata) -> str:
    try:
        checksum = drive_gateway_from_environment().verify_payroll_document(
            payload.drive_file_id, payload.ownership_metadata
        )
    except PayslipDocumentStorageError as exc:
        raise HTTPException(503, "Payslip storage is unavailable") from exc
    if checksum is None:
        raise HTTPException(422, "Drive document metadata does not match the payslip")
    return checksum


def existing_result(row: nc_payslip, payload: PayslipMetadata, owner: UUID) -> RegisteredPayslip:
    if (
        row.job_code != owner
        or row.pay_period != payload.pay_period
        or row.payslip_storage_provider != payload.storage_provider
        or row.payslip_s3_object_key != (payload.object_key if payload.storage_provider == PROVIDER_S3 else None)
        or row.payslip_s3_version_id != payload.s3_version_id
        or row.payslip_drive_file_id != payload.drive_file_id
    ):
        raise HTTPException(409, "External payslip ID is already registered with different metadata")
    return RegisteredPayslip(payslip_code=row.payslip_code, pay_period=row.pay_period, created=False)


@router.post(
    "/integrations/payroll/payslip-metadata",
    response_model=RegisteredPayslip,
    dependencies=[Depends(require_payroll)],
    responses={201: {"model": RegisteredPayslip, "description": "Payslip metadata registered"}},
)
def register_payslip_metadata(
    payload: PayslipMetadata, response: Response, db: Session = Depends(get_db)
) -> RegisteredPayslip:
    response.headers["Cache-Control"] = "no-store"
    # Serialize submissions for the same employee before checking the period.
    owner = db.scalar(
        select(nc_EmployeeDetails.user_id)
        .join(nc_user, nc_user.user_id == nc_EmployeeDetails.user_id)
        .where(
            nc_EmployeeDetails.employee_code == payload.employee_code,
            nc_EmployeeDetails.deleted.is_not(True),
            nc_user.deleted.is_not(True),
        )
        .with_for_update(of=nc_EmployeeDetails)
    )
    if owner is None:
        raise HTTPException(404, "Employee code was not found")

    by_external_id = select(nc_payslip).where(
        nc_payslip.external_payslip_id == payload.external_payslip_id
    )
    row = db.scalar(by_external_id)
    if row is not None:
        return existing_result(row, payload, owner)
    if db.scalar(
        select(nc_payslip.payslip_code)
        .where(nc_payslip.job_code == owner, nc_payslip.pay_period == payload.pay_period)
        .limit(1)
    ) is not None:
        raise HTTPException(409, "A payslip already exists for this employee and period")

    drive_checksum = None
    if payload.storage_provider == PROVIDER_GOOGLE_DRIVE:
        if db.scalar(select(nc_payslip.payslip_code).where(
            nc_payslip.payslip_drive_file_id == payload.drive_file_id
        ).limit(1)) is not None:
            raise HTTPException(409, "Drive document is already registered")
        drive_checksum = verify_drive_document(payload)
    else:
        verify_s3_document(payload)
    row = nc_payslip(
        job_code=owner,
        payslip_name=f"payslip-{payload.pay_period}.pdf",
        payslip_storage_provider=payload.storage_provider,
        payslip_s3_object_key=payload.object_key if payload.storage_provider == PROVIDER_S3 else None,
        payslip_drive_file_id=payload.drive_file_id,
        payslip_drive_sha256=drive_checksum,
        payslip_s3_version_id=payload.s3_version_id,
        external_payslip_id=payload.external_payslip_id,
        pay_period=payload.pay_period,
        lifecycle_status="published",
        version=1,
        published_at=datetime.now(timezone.utc),
    )
    try:
        db.add(row)
        db.flush()
        result = RegisteredPayslip(payslip_code=row.payslip_code, pay_period=row.pay_period, created=True)
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = db.scalar(by_external_id)
        if winner is not None:
            return existing_result(winner, payload, owner)
        if payload.drive_file_id and db.scalar(select(nc_payslip.payslip_code).where(
            nc_payslip.payslip_drive_sha256.is_not(None),
            nc_payslip.payslip_drive_file_id == payload.drive_file_id,
        ).limit(1)) is not None:
            raise HTTPException(409, "Drive document is already registered")
        raise

    response.status_code = 201
    return result
