"""HR policy uploads stored in Google Drive or AWS S3 run the same pipeline.

Cloud services are mocked: a fake Drive v3 client and a fake S3 client stand in
for the network, behind the real adapters. Database tests run on
nucleus_alembic_scratch through the shared ``postgres_db`` fixture.
"""

from __future__ import annotations

import io
import itertools
import json
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber
from fastapi.testclient import TestClient
from sqlalchemy import text

import services.document_storage as storage
import services.policy_library as library
from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday
from models.leave_policy_document import nc_leave_policy_document
from models.policy_version import nc_policy_version
from models.user import nc_user
from security import EMPLOYEE, HR_ADMIN, ORGANIZATION_ADMIN, create_jwt_token
from services.ai.leave.tools import leave_tools
from services.document_storage.google_drive import GoogleDriveDocumentStorage
from services.document_storage.s3 import S3DocumentStorage

_CODES = itertools.count(980000)
DRIVE, S3 = storage.PROVIDER_GOOGLE_DRIVE, storage.PROVIDER_S3


# --- a small real PDF with extractable text -----------------------------------------


def make_pdf(lines: list[str]) -> bytes:
    stream = "BT /F1 12 Tf 72 720 Td 16 TL " + " ".join(
        f"({line.replace('(', '').replace(')', '')}) Tj T*" for line in lines
    ) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


POLICY_PDF = make_pdf([
    "Bespoke Technology HR Policy",
    "1. Notice period",
    "The notice period after confirmation is 60 days.",
    "2. Salary",
    "Salary is paid in the first 5 working days of the following month.",
])


# --- mocked cloud services ----------------------------------------------------------


class _DriveNotFound(Exception):
    resp = SimpleNamespace(status=404)


class _Call:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeDrive:
    """The subset of the Drive v3 client the adapter uses, kept in memory."""

    def __init__(self):
        self.files_by_id: dict[str, dict] = {}
        self.fail_uploads = False
        self._ids = itertools.count(1)

    def files(self):
        return self

    def create(self, body, media_body, fields, supportsAllDrives):
        def run():
            if self.fail_uploads:
                raise RuntimeError("drive is down")
            assert supportsAllDrives is True
            file_id = f"drive-{next(self._ids)}"
            content = media_body.getbytes(0, media_body.size())
            self.files_by_id[file_id] = {
                "id": file_id, "name": body["name"], "mimeType": body["mimeType"], "parents": body["parents"],
                "appProperties": body.get("appProperties", {}), "size": str(len(content)),
                "modifiedTime": "2026-12-09T10:00:00Z", "trashed": False, "content": content,
            }
            return {k: v for k, v in self.files_by_id[file_id].items() if k != "content"}

        return _Call(run)

    def _item(self, fileId):
        if fileId not in self.files_by_id:
            raise _DriveNotFound()
        return self.files_by_id[fileId]

    def get(self, fileId, fields, supportsAllDrives):
        return _Call(lambda: {k: v for k, v in self._item(fileId).items() if k != "content"})

    def get_media(self, fileId, supportsAllDrives):
        return _Call(lambda: self._item(fileId)["content"])

    def update(self, fileId, body, supportsAllDrives):
        def run():
            self._item(fileId).update(body)
            return {}

        return _Call(run)


class FakeS3:
    """The subset of the boto3 S3 client the adapter uses, kept in memory."""

    def __init__(self):
        self.objects: dict[tuple[str, str], dict] = {}
        self.fail_uploads = False

    @staticmethod
    def _missing(operation):
        return ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, operation)

    def put_object(self, Bucket, Key, Body, ContentType, Metadata, **extra):
        if self.fail_uploads:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "PutObject")
        assert "ACL" not in extra, "objects must stay private"
        self.objects[(Bucket, Key)] = {"Body": Body, "ContentType": ContentType, "Metadata": Metadata, **extra}
        return {"ETag": '"etag"'}

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise self._missing("GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)]["Body"])}

    def head_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise self._missing("HeadObject")
        item = self.objects[(Bucket, Key)]
        return {"ContentType": item["ContentType"], "ContentLength": len(item["Body"]), "Metadata": item["Metadata"]}

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key), None)
        return {}


@pytest.fixture
def clouds(monkeypatch, tmp_path):
    """Both providers configured (Drive default) and backed by the fakes."""
    credentials = tmp_path / "sa.json"
    credentials.write_text("{}")
    monkeypatch.setenv("DOCUMENT_STORAGE_PROVIDER", DRIVE)
    monkeypatch.setenv("GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID", "upload-folder")
    monkeypatch.setenv("GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE", str(credentials))
    monkeypatch.setenv("AWS_S3_ENABLED", "true")
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_S3_BUCKET", "nucleus-hrms-documents")
    drive, s3 = FakeDrive(), FakeS3()
    real = storage.get_document_storage

    def build(provider, *, for_upload=True):
        adapter = real(provider, for_upload=for_upload)  # real settings checks
        adapter._client = drive if provider == DRIVE else s3
        return adapter

    monkeypatch.setattr(storage, "get_document_storage", build)
    return SimpleNamespace(drive=drive, s3=s3)


def _objects(clouds, provider):
    if provider == DRIVE:
        return {k: v for k, v in clouds.drive.files_by_id.items() if not v["trashed"]}
    return clouds.s3.objects


# --- database fixtures --------------------------------------------------------------


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (nc_company_holiday, nc_leave_outbox, nc_notification, nc_leave_policy_document, nc_policy_version):
        model.__table__.create(connection, checkfirst=True)
    # Commit = release this test's savepoint. Refused requests roll the session back;
    # the outer transaction is still rolled back after the test.
    postgres_db.commit()
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _user(session, level):
    code = next(_CODES)
    user = nc_user(user_code=code, accessLevel=level, emailID=f"storage-{code}@example.com",
                   firstName="Store", lastName=str(code), status=1, deleted=False)
    session.add(user)
    session.flush()
    session.add(nc_EmployeeDetails(user_id=user.user_id, employee_code=code, first_name="Store",
                                   full_name=f"Store {code}", is_disabled=False, consent_given=False, deleted=False))
    session.commit()
    return user


def _auth(user):
    return {"Authorization": f"Bearer {create_jwt_token(user.emailID, str(user.user_id))}"}


def _upload(client, user, provider=None, content=POLICY_PDF, name="HR Policy.pdf"):
    data = {"title": "HR Policy"}
    if provider:
        data["storage_provider"] = provider
    return client.post("/api/1.0/policies/upload", headers=_auth(user), data=data,
                       files={"file": (name, content, "application/pdf")})


def _versions(db):
    return db.query(nc_policy_version).order_by(nc_policy_version.version_number).all()


def _record(db):
    return db.query(nc_leave_policy_document).filter(nc_leave_policy_document.singleton_key == 1).one_or_none()


# --- adapters (no database) ---------------------------------------------------------


def test_s3_upload_is_private_encrypted_and_never_overwrites():
    import boto3

    client = boto3.client("s3", region_name="ap-south-1", aws_access_key_id="testing", aws_secret_access_key="testing")
    adapter = S3DocumentStorage(bucket="nucleus-hrms-documents", region="ap-south-1", client=client)
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, {
            "Bucket": "nucleus-hrms-documents", "Key": ANY,
            "Body": POLICY_PDF, "ContentType": "application/pdf",
            "Metadata": {"sha256": storage.sha256_hex(POLICY_PDF), "source": "nucleus-hr-policy"},
            "ServerSideEncryption": "AES256",
        })
        first = adapter.upload(file_name="HR Policy.pdf", mime_type="application/pdf", content=POLICY_PDF)
        stub.assert_no_pending_responses()
    second_key = adapter.object_key("HR Policy.pdf")
    assert first.object_id.startswith("hr-policies/") and first.object_id.endswith("/HR Policy.pdf")
    assert second_key != first.object_id
    assert first.size == len(POLICY_PDF) and first.checksum_sha256 == storage.sha256_hex(POLICY_PDF)


def test_s3_uses_kms_when_a_key_is_configured():
    fake = FakeS3()
    adapter = S3DocumentStorage(bucket="b", region="ap-south-1", kms_key_id="alias/nucleus", client=fake)
    stored = adapter.upload(file_name="p.pdf", mime_type="application/pdf", content=POLICY_PDF)
    saved = fake.objects[("b", stored.object_id)]
    assert saved["ServerSideEncryption"] == "aws:kms" and saved["SSEKMSKeyId"] == "alias/nucleus"


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_both_adapters_implement_the_same_interface(provider):
    adapter = (GoogleDriveDocumentStorage(folder_id="folder", client=FakeDrive()) if provider == DRIVE
               else S3DocumentStorage(bucket="b", region="ap-south-1", client=FakeS3()))
    assert isinstance(adapter, storage.DocumentStorage) and adapter.provider == provider
    stored = adapter.upload(file_name="Policy.pdf", mime_type="application/pdf", content=POLICY_PDF)
    assert stored.provider == provider and stored.size == len(POLICY_PDF)
    assert adapter.exists(stored.object_id)
    assert adapter.download(stored.object_id) == adapter.read_content(stored.object_id) == POLICY_PDF
    meta = adapter.metadata(stored.object_id)
    assert meta.mime_type == "application/pdf" and meta.size == len(POLICY_PDF)
    assert meta.checksum_sha256 == storage.sha256_hex(POLICY_PDF)
    adapter.delete(stored.object_id)
    assert not adapter.exists(stored.object_id)
    with pytest.raises(storage.DocumentNotFound):
        adapter.download(stored.object_id)


def test_drive_delete_moves_to_trash_and_never_hard_deletes():
    drive = FakeDrive()
    adapter = GoogleDriveDocumentStorage(folder_id="folder", client=drive)
    stored = adapter.upload(file_name="Policy.pdf", mime_type="application/pdf", content=POLICY_PDF)
    adapter.delete(stored.object_id)
    assert drive.files_by_id[stored.object_id]["trashed"] is True


def test_missing_s3_settings_leave_google_drive_available(monkeypatch, tmp_path):
    credentials = tmp_path / "sa.json"
    credentials.write_text("{}")
    monkeypatch.setenv("GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID", "folder")
    monkeypatch.setenv("GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE", str(credentials))
    monkeypatch.delenv("DOCUMENT_STORAGE_PROVIDER", raising=False)
    for name in ("AWS_S3_ENABLED", "AWS_S3_BUCKET", "AWS_REGION"):
        monkeypatch.delenv(name, raising=False)
    assert storage.configured_providers() == [DRIVE]
    assert storage.default_provider() == DRIVE  # the default stays Google Drive
    with pytest.raises(storage.DocumentStorageConfigError):
        storage.get_document_storage(S3)
    monkeypatch.setenv("AWS_S3_ENABLED", "true")  # enabled but no bucket
    assert storage.configured_providers() == [DRIVE]


def test_nothing_configured_keeps_uploads_in_the_database(monkeypatch):
    for name in ("GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID", "AWS_S3_ENABLED", "AWS_S3_BUCKET"):
        monkeypatch.delenv(name, raising=False)
    assert storage.configured_providers() == []
    assert storage.default_provider() == storage.PROVIDER_DATABASE


# --- the shared pipeline through the API ----------------------------------------------


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_upload_stores_in_the_chosen_provider_and_runs_the_shared_pipeline(client, db, clouds, monkeypatch, provider):
    calls = []
    real_extract = library.extract_passages_result

    def spy(content, mime_type):
        calls.append((content, mime_type))
        return real_extract(content, mime_type)

    monkeypatch.setattr(library, "extract_passages_result", spy)
    hr = _user(db, HR_ADMIN)

    response = _upload(client, hr, provider)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["storage_provider"] == provider and body["version_number"] == 1

    # Stored with the chosen provider only.
    stored = _objects(clouds, provider)
    other = _objects(clouds, S3 if provider == DRIVE else DRIVE)
    assert len(stored) == 1 and not other

    # Metadata persisted on the existing version table; the bytes live in the provider.
    (version,) = _versions(db)
    assert version.storage_provider == provider and version.content is None
    assert version.storage_object_id in {key if provider == DRIVE else key[1] for key in stored}
    assert version.file_name == "HR Policy.pdf" and version.mime_type == "application/pdf"
    assert version.file_size == len(POLICY_PDF)
    assert version.file_checksum_sha256 == storage.sha256_hex(POLICY_PDF)

    # The extractor ran once, on the bytes read back from the provider.
    assert calls == [(POLICY_PDF, "application/pdf")]
    assert "notice period after confirmation is 60 days" in version.extracted_text
    assert version.passages and all(p["page"] == 1 for p in version.passages)

    # The record the assistant reads now points at this version.
    record = _record(db)
    assert record.drive_file_id == f"nucleus-{version.version_id}"
    assert record.extracted_text == version.extracted_text and record.passages == version.passages


def test_drive_and_s3_produce_identical_processing_results(client, db, clouds):
    hr = _user(db, HR_ADMIN)
    assert _upload(client, hr, DRIVE).status_code == 201
    assert _upload(client, hr, S3).status_code == 201
    drive_version, s3_version = _versions(db)
    assert (drive_version.storage_provider, s3_version.storage_provider) == (DRIVE, S3)
    for field in ("extracted_text", "passages", "structure_uncertain", "content_hash", "file_checksum_sha256", "file_size"):
        assert getattr(drive_version, field) == getattr(s3_version, field), field


def test_default_provider_is_used_when_none_is_chosen(client, db, clouds, monkeypatch):
    hr = _user(db, HR_ADMIN)
    assert _upload(client, hr).json()["storage_provider"] == DRIVE
    monkeypatch.setenv("DOCUMENT_STORAGE_PROVIDER", S3)
    assert _upload(client, hr).json()["storage_provider"] == S3


def test_storage_options_list_configured_providers_for_managers_only(client, db, clouds):
    hr = _user(db, HR_ADMIN)
    options = client.get("/api/1.0/policies/storage-providers", headers=_auth(hr)).json()
    assert options == {
        "default": DRIVE,
        "providers": [{"id": DRIVE, "label": "Google Drive"}, {"id": S3, "label": "AWS S3"}],
    }
    assert "bucket" not in json.dumps(options).lower() and "folder" not in json.dumps(options).lower()
    employee = _user(db, EMPLOYEE)
    assert client.get("/api/1.0/policies/storage-providers", headers=_auth(employee)).status_code == 403


def test_choosing_s3_when_it_is_not_configured_is_refused_and_drive_keeps_working(client, db, clouds, monkeypatch):
    monkeypatch.setenv("AWS_S3_ENABLED", "false")
    hr = _user(db, HR_ADMIN)
    refused = _upload(client, hr, S3)
    assert refused.status_code == 422 and "AWS S3 is not configured" in refused.json()["message"]
    assert not clouds.s3.objects and not _versions(db)
    assert _upload(client, hr, DRIVE).status_code == 201
    assert client.get("/api/1.0/policies/storage-providers", headers=_auth(hr)).json()["providers"] == [
        {"id": DRIVE, "label": "Google Drive"}
    ]


def test_unknown_provider_is_refused(client, db, clouds):
    hr = _user(db, HR_ADMIN)
    assert _upload(client, hr, "dropbox").status_code == 422
    assert not _versions(db)


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_failed_upload_creates_no_version(client, db, clouds, provider):
    (clouds.drive if provider == DRIVE else clouds.s3).fail_uploads = True
    hr = _user(db, HR_ADMIN)
    response = _upload(client, hr, provider)
    assert response.status_code == 502
    assert "could not be stored" in response.json()["message"]
    assert not _versions(db) and _record(db) is None


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_failed_processing_removes_the_stored_file_and_creates_no_version(client, db, clouds, provider):
    hr = _user(db, HR_ADMIN)
    response = _upload(client, hr, provider, content=b"%PDF-1.4 not really a pdf")
    assert response.status_code == 422
    assert not _objects(clouds, provider)  # S3: deleted; Drive: moved to trash
    if provider == DRIVE:
        assert all(item["trashed"] for item in clouds.drive.files_by_id.values())
    assert not _versions(db) and _record(db) is None


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_validation_rules_are_the_same_for_both_providers(client, db, clouds, provider):
    hr = _user(db, HR_ADMIN)
    wrong = client.post("/api/1.0/policies/upload", headers=_auth(hr), data={"storage_provider": provider},
                        files={"file": ("notes.txt", b"hello", "text/plain")})
    empty = _upload(client, hr, provider, content=b"")
    assert (wrong.status_code, empty.status_code) == (422, 422)
    assert not _objects(clouds, provider) and not _versions(db)


@pytest.mark.parametrize("level", [EMPLOYEE])
def test_only_super_and_hr_admins_may_upload(client, db, clouds, level):
    user = _user(db, level)
    for provider in (DRIVE, S3):
        assert _upload(client, user, provider).status_code == 403
    no_login = client.post("/api/1.0/policies/upload", data={"storage_provider": S3},
                           files={"file": ("p.pdf", POLICY_PDF, "application/pdf")})
    assert no_login.status_code in (401, 403)
    assert not clouds.s3.objects and not clouds.drive.files_by_id and not _versions(db)


def test_super_admin_can_upload_to_s3(client, db, clouds):
    admin = _user(db, ORGANIZATION_ADMIN)
    assert _upload(client, admin, S3).status_code == 201


def test_versions_keep_their_own_provider_and_restore_reuses_the_stored_file(client, db, clouds, monkeypatch):
    hr = _user(db, HR_ADMIN)
    v1 = _upload(client, hr, DRIVE).json()
    v2 = _upload(client, hr, S3).json()
    restored = client.post(f"/api/1.0/policies/versions/{v1['version_id']}/restore", headers=_auth(hr), json={})
    assert restored.status_code == 200, restored.text
    assert restored.json()["storage_provider"] == DRIVE and restored.json()["version_number"] == 3
    rows = _versions(db)
    assert [r.storage_provider for r in rows] == [DRIVE, S3, DRIVE]
    assert rows[2].storage_object_id == rows[0].storage_object_id  # no copy
    assert len(clouds.drive.files_by_id) == 1 and len(clouds.s3.objects) == 1

    history = client.get("/api/1.0/policies/versions", headers=_auth(hr)).json()["versions"]
    assert [(v["version_number"], v["storage_label"]) for v in history] == [
        (3, "Google Drive"), (2, "AWS S3"), (1, "Google Drive"),
    ]

    # Each version is read from its own provider, whatever the current default is,
    # and even after S3 uploads are switched off.
    monkeypatch.setenv("DOCUMENT_STORAGE_PROVIDER", S3)
    monkeypatch.setenv("AWS_S3_ENABLED", "false")
    for version in (v1, v2):
        file = client.get(f"/api/1.0/policies/versions/{version['version_id']}/file", headers=_auth(hr))
        assert file.status_code == 200 and file.content == POLICY_PDF


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_employees_retrieve_the_current_file_from_its_provider(client, db, clouds, provider):
    hr, employee = _user(db, HR_ADMIN), _user(db, EMPLOYEE)
    version = _upload(client, hr, provider).json()

    current = client.get("/api/1.0/policies/current", headers=_auth(employee)).json()
    assert current["origin"] == "nucleus" and current["storage_provider"] == provider
    file = client.get("/api/1.0/policies/current/file", headers=_auth(employee))
    assert file.status_code == 200 and file.content == POLICY_PDF
    assert file.headers["content-type"] == "application/pdf"

    # The assistant's document links (view / download) for the same file.
    for suffix, disposition in (("file", "inline"), ("download", "attachment")):
        linked = client.get(f"/api/1.0/leaves/policy-documents/{version['file_id']}/{suffix}", headers=_auth(employee))
        assert linked.status_code == 200 and linked.content == POLICY_PDF
        assert linked.headers["content-disposition"].startswith(disposition)

    # Employees still cannot open the version history.
    assert client.get(f"/api/1.0/policies/versions/{version['version_id']}/file", headers=_auth(employee)).status_code == 403
    assert client.get("/api/1.0/policies/current/file").status_code in (401, 403)


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_missing_stored_file_reports_404_not_another_document(client, db, clouds, provider):
    hr = _user(db, HR_ADMIN)
    _upload(client, hr, provider)
    (version,) = _versions(db)
    if provider == DRIVE:
        clouds.drive.files_by_id[version.storage_object_id]["trashed"] = True
    else:
        clouds.s3.objects.clear()
    assert client.get("/api/1.0/policies/current/file", headers=_auth(hr)).status_code == 404


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_chatbot_answers_from_a_policy_stored_in_either_provider(client, db, clouds, provider):
    hr, employee = _user(db, HR_ADMIN), _user(db, EMPLOYEE)
    version = _upload(client, hr, provider).json()

    tools = {t.name: t for t in leave_tools({"member_id": str(employee.user_id)}, db)}
    answer = json.loads(tools["read_leave_policy_content"].invoke({"question": "What is the notice period after confirmation?"}))
    assert answer["file_id"] == version["file_id"]
    assert any("60 days" in passage["text"] for passage in answer["passages"])

    opened = json.loads(tools["open_leave_policy_document"].invoke({}))
    assert opened["view_path"].endswith(f"/{version['file_id']}/file")
    assert client.get(opened["view_path"], headers=_auth(employee)).content == POLICY_PDF


def test_existing_database_versions_and_text_edits_still_work(client, db, clouds):
    """Versions created before cloud storage (bytes in the database) are untouched."""
    hr = _user(db, HR_ADMIN)
    edited = client.put("/api/1.0/policies/text", headers=_auth(hr),
                        json={"title": "Policy", "text": "# Leave\nEmployees get 24 days."})
    assert edited.status_code == 200 and edited.json()["storage_provider"] == storage.PROVIDER_DATABASE
    (version,) = _versions(db)
    assert version.content == b"# Leave\nEmployees get 24 days." and version.storage_object_id is None
    file = client.get(f"/api/1.0/policies/versions/{version.version_id}/file", headers=_auth(hr))
    assert file.status_code == 200 and file.content == version.content
    assert not clouds.drive.files_by_id and not clouds.s3.objects


def test_database_rejects_a_cloud_version_without_a_locator(db):
    hr = _user(db, HR_ADMIN)
    savepoint = db.begin_nested()
    db.add(nc_policy_version(
        version_number=99, title="t", source="upload", file_name="p.pdf", mime_type="application/pdf",
        content=None, storage_provider=S3, storage_object_id=None, content_hash="0" * 64,
        extracted_text="x", passages=[], is_current=False, created_by=hr.user_id,
    ))
    with pytest.raises(Exception, match="ck_nc_policy_version_storage_locator"):
        db.flush()
    savepoint.rollback()


# --- the final database commit fails after the file was stored --------------------


def _fail_next_commit(db, monkeypatch):
    real_commit = db.commit
    state = {"armed": True}

    def commit():
        if state["armed"]:
            state["armed"] = False
            raise RuntimeError("database went away during commit")
        return real_commit()

    monkeypatch.setattr(db, "commit", commit)


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_failed_final_commit_removes_only_the_new_upload(client, db, clouds, monkeypatch, provider):
    hr, employee = _user(db, HR_ADMIN), _user(db, EMPLOYEE)
    first = _upload(client, hr, provider).json()
    (kept,) = _versions(db)
    kept_object = kept.storage_object_id

    _fail_next_commit(db, monkeypatch)
    failed = TestClient(app, raise_server_exceptions=False).post(
        "/api/1.0/policies/upload", headers=_auth(hr), data={"storage_provider": provider, "title": "Second"},
        files={"file": ("Second.pdf", POLICY_PDF, "application/pdf")},
    )
    assert failed.status_code == 500

    # The second file is gone from the provider; the first version's file is untouched.
    remaining = _objects(clouds, provider)
    assert list(remaining) == ([kept_object] if provider == DRIVE else [("nucleus-hrms-documents", kept_object)])
    if provider == DRIVE:
        assert [f["trashed"] for f in clouds.drive.files_by_id.values()] == [False, True]  # trash, not hard delete
    assert len(_versions(db)) == 1 and _record(db).drive_file_id == first["file_id"]
    file = client.get("/api/1.0/policies/current/file", headers=_auth(employee))
    assert file.status_code == 200 and file.content == POLICY_PDF


@pytest.mark.parametrize("provider", [DRIVE, S3])
def test_cleanup_never_removes_a_file_a_committed_version_uses(client, db, clouds, provider):
    hr = _user(db, HR_ADMIN)
    _upload(client, hr, provider)
    (version,) = _versions(db)
    ref = storage.StoredDocument(provider=provider, object_id=version.storage_object_id,
                                 file_name=version.file_name, mime_type=version.mime_type)
    library.discard_uncommitted_upload(db, ref)
    assert len(_objects(clouds, provider)) == 1
    assert client.get("/api/1.0/policies/current/file", headers=_auth(hr)).content == POLICY_PDF


def test_cleanup_keeps_the_file_when_the_database_cannot_confirm(clouds, monkeypatch):
    adapter = storage.get_document_storage(S3)
    stored = adapter.upload(file_name="p.pdf", mime_type="application/pdf", content=POLICY_PDF)

    class DownDb:
        def query(self, *args):
            raise RuntimeError("database unavailable")

        def rollback(self):
            pass

    library.discard_uncommitted_upload(DownDb(), stored)
    assert adapter.exists(stored.object_id)
