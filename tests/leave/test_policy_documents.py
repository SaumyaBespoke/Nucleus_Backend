"""Google Drive policy retrieval without a live Drive account.

Extraction and folder handling use an in-memory gateway. The configured
client is not constructed, and no folder id or credential is invented.
"""

import io
import itertools
import zipfile

import pytest
from PyPDF2 import PdfReader, PdfWriter
from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject
from sqlalchemy import text

from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from services.leave.policy_document_service import (
    CREDENTIALS_ENV,
    FOLDER_ENV,
    PolicyDocumentError,
    PolicyDocumentForbidden,
    PolicyDocumentNotFound,
    PolicyDocumentUnavailable,
    PolicyFile,
    download_policy_document,
    drive_from_environment,
    extract_passages,
    extract_text,
    list_policy_documents,
    policy_document_download_path,
    policy_document_text_path,
    policy_document_view_path,
    read_policy_document,
    safe_download_filename,
)

_CODES = itertools.count(520000)
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PDF = "application/pdf"


class Folder:
    def __init__(self, records):
        self.folder_id = "configured-folder"
        self.records = list(records)

    def list_folder(self, folder_id):
        assert folder_id == self.folder_id
        return [item for item, _payload in self.records]

    def download(self, file_id):
        for item, payload in self.records:
            if item.file_id == file_id and item.trashed is False:
                return payload, item.mime_type
        raise PolicyDocumentNotFound("policy document does not exist")


def _record(file_id, name, mime, modified, payload=b"", *, trashed=False):
    return PolicyFile(file_id, name, mime, modified, trashed), payload


def _docx(text: str) -> bytes:
    document = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def _pdf(text: str) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=144)
    page = writer.pages[0]
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 18 Tf 72 72 Td ({text}) Tj ET".encode("utf-8"))
    stream_ref = writer._add_object(stream)
    resources = DictionaryObject()
    font = DictionaryObject()
    font_ref = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    font[NameObject("/F1")] = font_ref
    resources[NameObject("/Font")] = font
    page[NameObject("/Resources")] = resources
    page[NameObject("/Contents")] = stream_ref
    buffer = io.BytesIO()
    writer.write(buffer)
    payload = buffer.getvalue()
    assert "Leave Policy" in (PdfReader(io.BytesIO(payload)).pages[0].extract_text() or text)
    return payload


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    return postgres_db


def _user(session, *, access_level=1):
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=access_level,
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    return user


def _employee(session, user):
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Leave",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    return employee


def test_pdf_and_docx_text_are_extracted():
    assert extract_text(_pdf("Leave Policy"), _PDF) == "Leave Policy"
    assert extract_text(_docx("Maternity leave"), _DOCX) == "Maternity leave"
    pdf_passages = extract_passages(_pdf("Leave Policy"), _PDF)
    assert pdf_passages[0].page == 1
    assert pdf_passages[0].text == "Leave Policy"
    docx_passages = extract_passages(_docx("Maternity leave"), _DOCX)
    assert docx_passages[0].section == "section-1"
    assert docx_passages[0].text == "Maternity leave"
    assert policy_document_text_path("file-123") == "/api/1.0/leaves/policy-documents/file-123"
    assert policy_document_view_path("file-123") == "/api/1.0/leaves/policy-documents/file-123/file"
    assert policy_document_download_path("file-123") == (
        "/api/1.0/leaves/policy-documents/file-123/download"
    )
    assert safe_download_filename("Leave Policy.pdf", _PDF) == "Leave Policy.pdf"
    assert safe_download_filename("Leave Policy", _DOCX) == "Leave Policy.docx"
    assert "/" not in safe_download_filename("../secret.pdf", _PDF)
    assert "\\" not in safe_download_filename("a\\b.pdf", _PDF)
    assert ":" not in safe_download_filename("a:b.pdf", _PDF)


def test_missing_trashed_and_updated_files(db, monkeypatch):
    monkeypatch.delenv(FOLDER_ENV, raising=False)
    monkeypatch.delenv(CREDENTIALS_ENV, raising=False)
    employee = _employee(db, _user(db))
    folder = Folder(
        [
            _record("leave", "Leave Policy.pdf", _PDF, "2026-01-01T00:00:00Z", _pdf("Leave Policy")),
            _record("old", "Handbook.docx", _DOCX, "2026-01-01T00:00:00Z", _docx("Handbook"), trashed=True),
        ]
    )

    listed = list_policy_documents(db, employee.user_id, folder)
    assert [item.file_id for item in listed] == ["leave"]

    with pytest.raises(PolicyDocumentNotFound):
        read_policy_document(db, employee.user_id, "missing", folder)
    with pytest.raises(PolicyDocumentNotFound):
        read_policy_document(db, employee.user_id, "old", folder)

    folder.records[0] = _record(
        "leave",
        "Leave Policy.pdf",
        _PDF,
        "2026-06-01T00:00:00Z",
        _pdf("Leave Policy"),
    )
    updated = read_policy_document(db, employee.user_id, "leave", folder)
    assert updated.modified_at == "2026-06-01T00:00:00Z"
    assert updated.text == "Leave Policy"


def test_access_level_does_not_grant_policy_access(db):
    admin = _user(db, access_level=3)
    folder = Folder([])

    with pytest.raises(PolicyDocumentForbidden):
        list_policy_documents(db, admin.user_id, folder)


def test_active_hr_reviewer_can_list_without_an_employee_row(db):
    reviewer = _user(db, access_level=1)
    reviewer.accessLevel = 5
    db.flush()
    folder = Folder([_record("handbook", "Employee Handbook.docx", _DOCX, None, _docx("Handbook"))])

    listed = list_policy_documents(db, reviewer.user_id, folder)

    assert listed[0].name == "Employee Handbook.docx"


def test_unconfigured_drive_fails_before_a_client_is_built(monkeypatch):
    monkeypatch.delenv(FOLDER_ENV, raising=False)
    monkeypatch.delenv(CREDENTIALS_ENV, raising=False)

    with pytest.raises(PolicyDocumentUnavailable, match=FOLDER_ENV):
        drive_from_environment()


def test_unsupported_format_is_rejected():
    with pytest.raises(PolicyDocumentError, match="unsupported document format"):
        extract_text(b"notes", "text/plain")


def test_drive_failure_is_reported_without_credentials(db):
    employee = _employee(db, _user(db))

    class Broken:
        folder_id = "configured-folder"

        def list_folder(self, folder_id):
            raise PolicyDocumentUnavailable("Google Drive request failed")

    with pytest.raises(PolicyDocumentUnavailable, match="Google Drive request failed") as failure:
        list_policy_documents(db, employee.user_id, Broken())
    assert "secret" not in str(failure.value)
    assert "://" not in str(failure.value)
