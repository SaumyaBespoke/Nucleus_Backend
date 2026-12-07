"""Private cloud payslip readers."""

from services.payroll.storage.google_drive import GoogleDrivePayslipDocumentStore, drive_gateway_from_environment
from services.payroll.storage.s3 import S3PayslipDocumentStore
from services.payroll.storage.types import (
    PROVIDER_GOOGLE_DRIVE,
    PROVIDER_S3,
    PayslipDocumentStorageConfigError,
    PayslipDocumentStorageError,
)


def get_payslip_document_store(*, provider: str):
    if provider == PROVIDER_GOOGLE_DRIVE:
        return GoogleDrivePayslipDocumentStore(drive_gateway_from_environment())
    if provider == PROVIDER_S3:
        return S3PayslipDocumentStore()
    raise PayslipDocumentStorageConfigError("Unrecognized cloud payslip provider")
