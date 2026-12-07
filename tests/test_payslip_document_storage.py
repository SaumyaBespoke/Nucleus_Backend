"""Cloud locator and Drive read-only configuration checks."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.payroll.payslip_documents import stored_ref_from_payslip
from services.payroll.storage import get_payslip_document_store
from services.payroll.storage.google_drive import GoogleDrivePayslipGateway
from services.payroll.storage.types import PayslipDocumentStorageConfigError


@pytest.mark.parametrize("provider, local_path, drive_id, s3_key, expected", [
    ("google_drive", None, "file-id", None, "google_drive"),
    ("s3", None, None, "folder/file.pdf", "s3"),
    ("google_drive", None, None, None, None),
    ("google_drive", "legacy.pdf", "file-id", None, None),
    ("s3", None, "file-id", "file.pdf", None),
    ("s3", None, None, "   ", None),
    ("local", "legacy.pdf", None, None, None),
    (None, "gdrive:old-id", None, None, None),
])
def test_only_valid_cloud_locators_are_resolved(provider, local_path, drive_id, s3_key, expected):
    row = SimpleNamespace(
        payslip_storage_provider=provider,
        payslip_file_path=local_path,
        payslip_drive_file_id=drive_id,
        payslip_s3_object_key=s3_key,
    )
    ref = stored_ref_from_payslip(row)
    assert (ref.provider if ref else None) == expected


def test_local_store_is_unavailable():
    with pytest.raises(PayslipDocumentStorageConfigError):
        get_payslip_document_store(provider="local")


@pytest.mark.parametrize("metadata, expected", [
    ({"mimeType": "application/pdf"}, True),
    ({"mimeType": "application/pdf", "trashed": True}, False),
    ({"mimeType": "application/pdf", "capabilities": {"canDownload": False}}, False),
    ({"mimeType": "text/plain"}, False),
])
def test_drive_availability_respects_permissions(metadata, expected):
    client = Mock()
    client.files.return_value.get.return_value.execute.return_value = metadata
    assert GoogleDrivePayslipGateway(client).file_exists("file-id") is expected
