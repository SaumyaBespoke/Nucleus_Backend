"""Original policy file viewing and download without a live Drive account."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from database import get_db
import security
from endpoints import leaves
from services.leave.policy_document_service import (
    PolicyDocumentBytes,
    PolicyDocumentError,
    PolicyDocumentForbidden,
    PolicyDocumentNotFound,
    PolicyFile,
    download_policy_document,
    read_policy_document,
    safe_download_filename,
)

_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PDF = "application/pdf"
_GOOGLE_DOC = "application/vnd.google-apps.document"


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
                if item.mime_type == _GOOGLE_DOC:
                    return payload, _DOCX
                return payload, item.mime_type
        raise PolicyDocumentNotFound("policy document does not exist")


def _record(file_id, name, mime, modified, payload=b"", *, trashed=False):
    return PolicyFile(file_id, name, mime, modified, trashed), payload


@pytest.fixture
def authorize(monkeypatch):
    monkeypatch.setattr(
        "services.leave.policy_document_service._authorize",
        lambda session, member_id: None,
    )


def test_download_returns_original_pdf_bytes(authorize):
    payload = b"%PDF-1.4 leave-policy"
    folder = Folder([
        _record("leave", "Leave Policy.pdf", _PDF, "2026-01-01T00:00:00Z", payload),
        _record("old", "Old.pdf", _PDF, "2026-01-01T00:00:00Z", b"old", trashed=True),
    ])

    document = download_policy_document(None, uuid.uuid4(), "leave", folder)

    assert document.content == payload
    assert document.mime_type == _PDF
    assert document.download_filename == "Leave Policy.pdf"
    with pytest.raises(PolicyDocumentNotFound):
        download_policy_document(None, uuid.uuid4(), "missing", folder)
    with pytest.raises(PolicyDocumentNotFound):
        download_policy_document(None, uuid.uuid4(), "old", folder)


def test_google_doc_download_exports_docx(authorize):
    payload = b"PK\x03\x04-docx-bytes"
    folder = Folder([
        _record("gdoc", "Handbook", _GOOGLE_DOC, "2026-02-01T00:00:00Z", payload),
    ])

    document = download_policy_document(None, uuid.uuid4(), "gdoc", folder)

    assert document.content == payload
    assert document.mime_type == _DOCX
    assert document.download_filename == "Handbook.docx"


def test_unsupported_format_is_rejected_for_download(authorize):
    folder = Folder([
        _record("notes", "notes.txt", "text/plain", None, b"notes"),
    ])

    with pytest.raises(PolicyDocumentError, match="unsupported document format"):
        download_policy_document(None, uuid.uuid4(), "notes", folder)


def test_oversized_policy_payload_is_rejected(authorize, monkeypatch):
    from services.leave import policy_document_service as service

    monkeypatch.setattr(service, "MAX_POLICY_FILE_BYTES", 16)
    folder = Folder([
        _record("leave", "Leave Policy.pdf", _PDF, None, b"%PDF-too-large-payload"),
    ])

    with pytest.raises(PolicyDocumentError, match="allowed size"):
        download_policy_document(None, uuid.uuid4(), "leave", folder)


def test_unauthorized_caller_cannot_download(monkeypatch):
    monkeypatch.setattr(
        "services.leave.policy_document_service._authorize",
        lambda session, member_id: (_ for _ in ()).throw(
            PolicyDocumentForbidden("an active employee or HR Admin is required")
        ),
    )
    folder = Folder([
        _record("leave", "Leave Policy.pdf", _PDF, None, b"%PDF"),
    ])

    with pytest.raises(PolicyDocumentForbidden):
        download_policy_document(None, uuid.uuid4(), "leave", folder)


def test_guessed_file_id_outside_folder_is_not_served(authorize):
    folder = Folder([
        _record("leave", "Leave Policy.pdf", _PDF, None, b"%PDF-leave"),
    ])

    class Outside(Folder):
        def download(self, file_id):
            if file_id == "secret-other-drive-file":
                return b"%PDF-secret", _PDF
            return super().download(file_id)

    with pytest.raises(PolicyDocumentNotFound):
        download_policy_document(None, uuid.uuid4(), "secret-other-drive-file", Outside(folder.records))


def test_text_extraction_still_works_alongside_download(authorize):
    from tests.leave.test_policy_documents import _docx, _pdf

    folder = Folder([
        _record("leave", "Leave Policy.pdf", _PDF, None, _pdf("Leave Policy")),
        _record("handbook", "Handbook.docx", _DOCX, None, _docx("Handbook body")),
    ])

    text = read_policy_document(None, uuid.uuid4(), "leave", folder)
    binary = download_policy_document(None, uuid.uuid4(), "handbook", folder)

    assert text.text == "Leave Policy"
    assert binary.mime_type == _DOCX
    assert binary.download_filename == "Handbook.docx"


def test_safe_download_filename_strips_path_parts():
    cleaned_path = safe_download_filename("../../etc/passwd", _PDF)
    assert "/" not in cleaned_path
    assert cleaned_path.endswith(".pdf")
    cleaned = safe_download_filename("Leave\\Policy?.pdf", _PDF)
    assert "\\" not in cleaned
    assert "?" not in cleaned
    assert cleaned.endswith(".pdf")


app = FastAPI()
app.include_router(leaves.router, prefix="/api/1.0")


class _Session:
    def begin_nested(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def commit(self):
        return None

    def rollback(self):
        return None


@pytest.fixture
def client(monkeypatch):
    member_id = uuid.uuid4()

    def _db():
        yield _Session()

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[security.get_current_user] = lambda: {
        "member_id": str(member_id),
    }
    monkeypatch.setattr("endpoints.leaves.actor_id", lambda current_user: member_id)
    yield TestClient(app), member_id
    app.dependency_overrides.clear()


def test_http_view_and_download_serve_original_bytes(client, monkeypatch):
    test_client, member_id = client
    payload = b"%PDF-1.4 original-bytes"
    document = PolicyDocumentBytes(
        file_id="leave",
        name="Leave Policy.pdf",
        mime_type=_PDF,
        modified_at="2026-01-01T00:00:00Z",
        content=payload,
        download_filename="Leave Policy.pdf",
    )
    seen = []

    def download(session, user_id, file_id, gateway=None):
        seen.append((user_id, file_id))
        assert user_id == member_id
        return document

    monkeypatch.setattr("endpoints.leaves.download_policy_document", download)

    viewed = test_client.get("/api/1.0/leaves/policy-documents/leave/file")
    downloaded = test_client.get("/api/1.0/leaves/policy-documents/leave/download")

    assert viewed.status_code == 200
    assert viewed.content == payload
    assert viewed.headers["content-type"].startswith(_PDF)
    assert "inline" in viewed.headers["content-disposition"]
    assert "Leave Policy.pdf" in viewed.headers["content-disposition"]
    assert viewed.headers["cache-control"] == "no-store, private, max-age=0"
    assert downloaded.status_code == 200
    assert downloaded.content == payload
    assert "attachment" in downloaded.headers["content-disposition"]
    assert seen == [(member_id, "leave"), (member_id, "leave")]


def test_http_download_maps_service_failures(client, monkeypatch):
    test_client, _member_id = client

    monkeypatch.setattr(
        "endpoints.leaves.download_policy_document",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            PolicyDocumentForbidden("an active employee or HR Admin is required")
        ),
    )
    denied = test_client.get("/api/1.0/leaves/policy-documents/leave/download")
    assert denied.status_code == 403
    assert denied.json()["detail"] == "an active employee or HR Admin is required"

    monkeypatch.setattr(
        "endpoints.leaves.download_policy_document",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            PolicyDocumentNotFound("policy document does not exist")
        ),
    )
    missing = test_client.get("/api/1.0/leaves/policy-documents/leave/file")
    assert missing.status_code == 404

    monkeypatch.setattr(
        "endpoints.leaves.download_policy_document",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            PolicyDocumentError("unsupported document format")
        ),
    )
    unsupported = test_client.get("/api/1.0/leaves/policy-documents/leave/file")
    assert unsupported.status_code == 422
