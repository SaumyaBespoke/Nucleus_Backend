"""Phase 4.2: persistent file storage under FILE_STORAGE_ROOT.

Unit tests use temporary directories for both the storage root and the "repository"
(where files lived before the root was configurable). HTTP tests run on
nucleus_alembic_scratch through the shared rolled-back ``postgres_db``, with the
storage root in a temporary directory, so nothing is written into the repository.
"""

import itertools
import uuid
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

import security
from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.job_posting import nc_job_posting
from models.referral import nc_referral
from models.user import nc_user
from security import create_jwt_token
from services import uploads

_CODES = itertools.count(950000)
PDF = b"%PDF-1.4\n% Nucleus test\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def root(tmp_path, monkeypatch):
    """FILE_STORAGE_ROOT in a temporary directory, and a fake repository for old files."""
    repo = tmp_path / "repo"
    monkeypatch.setattr(uploads, "PROJECT_ROOT", repo)
    monkeypatch.setattr(uploads, "DEFAULT_STORAGE_ROOT", repo / "uploads")
    storage = tmp_path / "volume" / "files"
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(storage))
    return storage


# --- the storage root ----------------------------------------------------------------------


def test_default_root_is_the_repository_uploads_folder(monkeypatch):
    monkeypatch.delenv("FILE_STORAGE_ROOT", raising=False)
    assert uploads.storage_root() == uploads.PROJECT_ROOT / "uploads"
    monkeypatch.setenv("FILE_STORAGE_ROOT", "   ")
    assert uploads.storage_root() == uploads.PROJECT_ROOT / "uploads"


def test_absolute_root_is_used_as_is(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(tmp_path / "files"))
    assert uploads.storage_root() == tmp_path / "files"


def test_relative_root_is_resolved_against_the_repository_not_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FILE_STORAGE_ROOT", "data/files")
    assert uploads.storage_root() == uploads.PROJECT_ROOT / "data" / "files"


def test_folders_are_created_automatically(root):
    assert not root.exists()
    assert uploads.ensure_storage_dirs() == root
    assert {p.name for p in root.iterdir()} == {"employees", "JD", "resumes"}
    uploads.ensure_storage_dirs()  # idempotent


def test_startup_creates_the_folders(root):
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
    assert (root / "employees").is_dir() and (root / "JD").is_dir() and (root / "resumes").is_dir()


# --- employee file references ----------------------------------------------------------------


def test_new_files_go_under_the_root_with_the_same_reference_format(root):
    reference = uploads.save_bytes(7, "photo", "png", PNG)
    assert reference.startswith("uploads/employees/7/photo/") and reference.endswith(".png")
    stored = root / "employees" / "7" / "photo" / Path(reference).name
    assert stored.read_bytes() == PNG
    assert uploads.resolve_stored_file(7, reference) == stored.resolve()
    assert not (uploads.PROJECT_ROOT / reference).exists()  # nothing written to the repository


def test_files_written_before_the_root_was_configured_are_still_found(root):
    reference = "uploads/employees/7/documents/old.pdf"
    old = uploads.PROJECT_ROOT / reference
    old.parent.mkdir(parents=True)
    old.write_bytes(PDF)
    assert uploads.resolve_stored_file(7, reference) == old.resolve()

    # Once copied into the new root, that copy wins.
    moved = root / "employees" / "7" / "documents" / "old.pdf"
    moved.parent.mkdir(parents=True)
    moved.write_bytes(PDF)
    assert uploads.resolve_stored_file(7, reference) == moved.resolve()


def test_windows_style_references_still_resolve(root):
    reference = uploads.save_bytes(7, "photo", "png", PNG)
    assert uploads.resolve_stored_file(7, reference.replace("/", "\\")).read_bytes() == PNG


@pytest.mark.parametrize("reference", [
    "uploads/employees/8/photo/x.png",              # another employee's folder
    "uploads/employees/7/../8/photo/x.png",
    "uploads/../../secret.txt",
    "../../etc/passwd",
    "uploads/JD/" + str(uuid.uuid4()) + ".pdf",      # outside the employee folders
])
def test_references_outside_the_employee_folder_are_refused(root, reference):
    with pytest.raises(HTTPException) as refused:
        uploads.resolve_stored_file(7, reference)
    assert refused.value.status_code == 403


def test_missing_file_is_404(root):
    with pytest.raises(HTTPException) as missing:
        uploads.resolve_stored_file(7, "uploads/employees/7/photo/none.png")
    assert missing.value.status_code == 404


def test_remove_deletes_the_file_wherever_it_is(root):
    new = uploads.save_bytes(7, "photo", "png", PNG)
    uploads.remove_stored_file(7, new)
    assert not (root / new.replace("uploads/", "", 1)).exists()

    old = uploads.PROJECT_ROOT / "uploads/employees/7/photo/old.png"
    old.parent.mkdir(parents=True)
    old.write_bytes(PNG)
    uploads.remove_stored_file(7, "uploads/employees/7/photo/old.png")
    assert not old.exists()

    outside = root / "employees" / "8" / "photo" / "keep.png"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(PNG)
    uploads.remove_stored_file(7, "uploads/employees/8/photo/keep.png")  # not this employee's: kept
    assert outside.exists()


def test_recruitment_files_need_a_known_folder_and_a_uuid(root):
    file_id = str(uuid.uuid4())
    path = uploads.save_recruitment_pdf("JD", file_id, PDF)
    assert path == root / "JD" / f"{file_id}.pdf" and path.read_bytes() == PDF
    with pytest.raises(ValueError):
        uploads.save_recruitment_pdf("JD", "../../escape", PDF)
    with pytest.raises(ValueError):
        uploads.save_recruitment_pdf("../etc", file_id, PDF)


# --- HTTP routes -----------------------------------------------------------------------------


@pytest.fixture
def db(postgres_db, monkeypatch, root):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    from models.employeeDocument import nc_EmployeeDocument
    from models.leave_notification import nc_leave_outbox, nc_notification
    from models.profileChange import nc_ProfileChange

    connection = postgres_db.connection()
    for model in (nc_EmployeeDocument, nc_ProfileChange, nc_leave_outbox, nc_notification, nc_job_posting,
                  nc_referral):
        model.__table__.create(connection, checkfirst=True)
    postgres_db.commit()
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _person(db, level, first="Kabir"):
    code = next(_CODES)
    login = nc_user(user_code=code, firstName=first, lastName="Rao", emailID=f"{first.lower()}.{code}@example.com",
                    accessLevel=level, status=1, deleted=False)
    db.add(login)
    db.flush()
    profile = nc_EmployeeDetails(employee_code=code, user_id=login.user_id, first_name=first, last_name="Rao",
                                 full_name=f"{first} Rao", deleted=False)
    db.add(profile)
    db.commit()
    return login, profile


def _auth(login):
    return {"Authorization": f"Bearer {create_jwt_token(str(login.emailID), str(login.user_id))}"}


def test_photo_upload_and_retrieval_use_the_root(db, client, root):
    owner, profile = _person(db, security.EMPLOYEE)
    uploaded = client.post("/api/1.0/uploadProfilePhoto", headers=_auth(owner),
                           files={"file": ("me.png", PNG, "image/png")})
    assert uploaded.status_code == 200, uploaded.text
    reference = uploaded.json()["profile_photograph"]
    assert reference.startswith(f"uploads/employees/{profile.employee_code}/photo/")
    assert (root / reference.replace("uploads/", "", 1)).read_bytes() == PNG

    fetched = client.get("/api/1.0/profilePhoto", headers=_auth(owner))
    assert fetched.status_code == 200 and fetched.content == PNG

    # Replacing the photo removes the previous file, as before.
    again = client.post("/api/1.0/uploadProfilePhoto", headers=_auth(owner),
                        files={"file": ("me2.png", PNG + b"2", "image/png")})
    assert again.status_code == 200
    assert not (root / reference.replace("uploads/", "", 1)).exists()


def test_photo_written_before_the_root_existed_is_still_served(db, client, root):
    owner, profile = _person(db, security.EMPLOYEE)
    reference = f"uploads/employees/{profile.employee_code}/photo/legacy.png"
    old = uploads.PROJECT_ROOT / reference
    old.parent.mkdir(parents=True)
    old.write_bytes(PNG)
    profile.profile_photograph = reference
    db.commit()

    fetched = client.get("/api/1.0/profilePhoto", headers=_auth(owner))
    assert fetched.status_code == 200 and fetched.content == PNG


def test_photo_access_rules_are_unchanged(db, client):
    owner, profile = _person(db, security.EMPLOYEE)
    client.post("/api/1.0/uploadProfilePhoto", headers=_auth(owner), files={"file": ("me.png", PNG, "image/png")})
    other = {"employee_code": profile.employee_code}

    for level in (security.EMPLOYEE, security.RECRUITER):
        intruder, _ = _person(db, level, "Other")
        assert client.get("/api/1.0/profilePhoto", params=other, headers=_auth(intruder)).status_code == 403
        assert client.post("/api/1.0/uploadProfilePhoto", params=other, headers=_auth(intruder),
                           files={"file": ("x.png", PNG, "image/png")}).status_code == 403
    hr, _ = _person(db, security.HR_ADMIN, "Hema")
    assert client.get("/api/1.0/profilePhoto", params=other, headers=_auth(hr)).status_code == 200
    assert client.get("/api/1.0/profilePhoto").status_code in (401, 403)


def test_photo_validation_is_unchanged(db, client):
    owner, _ = _person(db, security.EMPLOYEE)
    refused = client.post("/api/1.0/uploadProfilePhoto", headers=_auth(owner),
                          files={"file": ("me.png", PDF, "image/png")})
    assert refused.status_code == 400


def test_document_upload_and_download_use_the_root(db, client, root):
    owner, profile = _person(db, security.EMPLOYEE)
    uploaded = client.post("/api/1.0/employeeDocuments", headers=_auth(owner), data={"document_type": "OTHER"},
                           files={"file": ("cv.pdf", PDF, "application/pdf")})
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["tid"]
    stored = list((root / "employees" / str(profile.employee_code) / "documents").iterdir())
    assert len(stored) == 1 and stored[0].read_bytes() == PDF

    downloaded = client.get(f"/api/1.0/employeeDocuments/{document_id}", headers=_auth(owner))
    assert downloaded.status_code == 200 and downloaded.content == PDF

    intruder, _ = _person(db, security.RECRUITER, "Other")
    assert client.get(f"/api/1.0/employeeDocuments/{document_id}", headers=_auth(intruder)).status_code == 403
    hr, _ = _person(db, security.HR_ADMIN, "Hema")
    assert client.get(f"/api/1.0/employeeDocuments/{document_id}", headers=_auth(hr)).status_code == 200


def _job_form(**overrides):
    form = {"postingName": "Backend Engineer", "postingLocation": "Bengaluru", "expRequired": "3",
            "lowestSalaryRange": "100", "highestSalaryRange": "200"}
    form.update(overrides)
    return form


@pytest.mark.parametrize("level", [security.RECRUITER, security.ORGANIZATION_ADMIN])
def test_job_description_is_stored_under_the_root(db, client, root, level):
    recruiter, _ = _person(db, level, "Rita")
    created = client.post("/api/1.0/createJobposting", headers=_auth(recruiter), data=_job_form(),
                          files={"document": ("jd.pdf", PDF, "application/pdf")})
    assert created.status_code == 200, created.text
    job_id = created.json()["job_id"]
    assert (root / "JD" / f"{job_id}.pdf").read_bytes() == PDF
    row = db.get(nc_job_posting, uuid.UUID(job_id))
    assert row.pdf_file_path == f"./JD/{job_id}.pdf"  # the stored reference is unchanged


@pytest.mark.parametrize("name, data, content_type", [
    ("jd.pdf", PNG, "application/pdf"),              # wrong content despite the name
    ("jd.exe", b"MZ\x90\x00", "application/octet-stream"),
    ("jd.pdf", b"", "application/pdf"),
    ("jd.pdf", b"%PDF" + b"0" * uploads.DOCUMENT_MAX_BYTES, "application/pdf"),
], ids=["png-named-pdf", "exe", "empty", "over-10mb"])  # short ids: the payload must not end up in the id
def test_job_description_must_be_a_pdf_within_the_limit(db, client, root, name, data, content_type):
    recruiter, _ = _person(db, security.RECRUITER, "Rita")
    before = db.query(nc_job_posting).count()
    refused = client.post("/api/1.0/createJobposting", headers=_auth(recruiter), data=_job_form(),
                          files={"document": (name, data, content_type)})
    assert refused.status_code == 400
    assert db.query(nc_job_posting).count() == before
    assert not any((root / "JD").glob("*"))


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.HR_ADMIN])
def test_job_posting_roles_are_unchanged(db, client, root, level):
    actor, _ = _person(db, level, "Eve")
    refused = client.post("/api/1.0/createJobposting", headers=_auth(actor), data=_job_form(),
                          files={"document": ("jd.pdf", PDF, "application/pdf")})
    assert refused.status_code == 403
    assert not any((root / "JD").glob("*"))


def _job(db, recruiter):
    job = nc_job_posting(job_id=uuid.uuid4(), postingName="QA", postingLocation="Pune", experienceRequired=1,
                         status=1, created_by=recruiter.user_id, pdf_file_path="./JD/x.pdf")
    db.add(job)
    db.commit()
    return job


def _referral_form(job):
    return {"job_id": str(job.job_id), "name": "Asha Nair", "emailID": "asha.nair@example.com", "domain": "QA",
            "techStack": "Python", "experience": "2", "familiarity": "Colleague", "duration": "3"}


def test_resume_is_stored_under_the_root(db, client, root):
    recruiter, _ = _person(db, security.RECRUITER, "Rita")
    employee, _ = _person(db, security.EMPLOYEE)
    job = _job(db, recruiter)
    referred = client.post("/api/1.0/referral", headers=_auth(employee), data=_referral_form(job),
                           files={"document": ("asha.pdf", PDF, "application/pdf")})
    assert referred.status_code == 200, referred.text
    ref_id = referred.json()["referenceID"]
    assert (root / "resumes" / f"{ref_id}.pdf").read_bytes() == PDF


def test_referral_without_a_resume_still_works(db, client, root):
    recruiter, _ = _person(db, security.RECRUITER, "Rita")
    employee, _ = _person(db, security.EMPLOYEE)
    job = _job(db, recruiter)
    referred = client.post("/api/1.0/referral", headers=_auth(employee), data=_referral_form(job))
    assert referred.status_code == 200, referred.text
    assert not any((root / "resumes").glob("*"))


@pytest.mark.parametrize("name, data", [
    ("asha.pdf", PNG),
    ("asha.docx", b"PK\x03\x04docx"),
    ("asha.pdf", b"%PDF" + b"0" * uploads.DOCUMENT_MAX_BYTES),
], ids=["png-named-pdf", "docx", "over-10mb"])
def test_resume_must_be_a_pdf_within_the_limit(db, client, root, name, data):
    recruiter, _ = _person(db, security.RECRUITER, "Rita")
    employee, _ = _person(db, security.EMPLOYEE)
    job = _job(db, recruiter)
    before = db.query(nc_referral).count()
    refused = client.post("/api/1.0/referral", headers=_auth(employee), data=_referral_form(job),
                          files={"document": (name, data, "application/pdf")})
    assert refused.status_code == 400
    assert db.query(nc_referral).count() == before
    assert not any((root / "resumes").glob("*"))


def test_failed_save_leaves_no_orphan_file(db, client, root, monkeypatch):
    recruiter, _ = _person(db, security.RECRUITER, "Rita")
    employee, _ = _person(db, security.EMPLOYEE)
    job = _job(db, recruiter)

    def _fail():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(db, "commit", _fail)
    failed = client.post("/api/1.0/referral", headers=_auth(employee), data=_referral_form(job),
                         files={"document": ("asha.pdf", PDF, "application/pdf")})
    assert failed.status_code == 500
    assert not any((root / "resumes").glob("*"))


def test_recruitment_uploads_require_login(client):
    assert client.post("/api/1.0/referral").status_code in (401, 403)
    assert client.post("/api/1.0/createJobposting").status_code in (401, 403)
