"""Company policy managed in Nucleus: who can do what, versions, restore,
and the assistant's policy record following the current version.

Runs on nucleus_alembic_scratch through the shared ``postgres_db`` fixture.
"""

import io
import itertools

import pytest
import zipfile
from fastapi.testclient import TestClient
from sqlalchemy import text

from database import get_db
from main import app
from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday
from models.leave_policy_document import nc_leave_policy_document
from models.policy_version import nc_policy_version
from models.user import nc_user
from security import EMPLOYEE, HR_ADMIN, ORGANIZATION_ADMIN, PAYROLL_ADMIN, create_jwt_token
from services.policy_library import text_passages

_CODES = itertools.count(970000)
POLICY = "# Leave\nEmployees get 24 days of earned leave.\n\n# Work from home\nUp to 2 days a week."


@pytest.fixture
def db(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (nc_company_holiday, nc_leave_outbox, nc_notification, nc_leave_policy_document, nc_policy_version):
        model.__table__.create(connection, checkfirst=True)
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
    user = nc_user(user_code=code, accessLevel=level, emailID=f"policy-{code}@example.com",
                   firstName="Pol", lastName=str(code), status=1, deleted=False)
    session.add(user)
    session.flush()
    session.add(nc_EmployeeDetails(user_id=user.user_id, employee_code=code, first_name="Pol",
                                   full_name=f"Pol {code}", is_disabled=False, consent_given=False, deleted=False))
    session.flush()
    return user


def _auth(user):
    return {"Authorization": f"Bearer {create_jwt_token(user.emailID, str(user.user_id))}"}


def _edit(client, user, body=POLICY, title="Company Policy"):
    return client.put("/api/1.0/policies/text", json={"title": title, "text": body, "note": "test"}, headers=_auth(user))


def _docx(*paragraphs) -> bytes:
    """A minimal Word (.docx) file with one paragraph per argument."""
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>"
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_text_is_split_into_sections_at_headings():
    passages = text_passages(POLICY)
    assert [p["section"] for p in passages] == ["Leave", "Work from home"]
    assert "24 days" in passages[0]["text"]


@pytest.mark.parametrize("level", [ORGANIZATION_ADMIN, HR_ADMIN])
def test_super_and_hr_admins_edit_the_policy_and_the_assistant_record_follows(client, db, level):
    admin = _user(db, level)
    response = _edit(client, admin)
    assert response.status_code == 200, response.text
    assert response.json()["version_number"] == 1
    record = db.query(nc_leave_policy_document).one()
    assert record.drive_file_id == response.json()["file_id"]
    assert "24 days" in record.extracted_text
    assert [p["section"] for p in record.passages] == ["Leave", "Work from home"]


@pytest.mark.parametrize("level", [EMPLOYEE, PAYROLL_ADMIN])
def test_other_roles_cannot_change_or_list_versions(client, db, level):
    actor = _user(db, level)
    assert _edit(client, actor).status_code == 403
    upload = client.post(
        "/api/1.0/policies/upload",
        files={"file": ("p.docx", _docx("x"), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers=_auth(actor),
    )
    assert upload.status_code == 403
    assert client.get("/api/1.0/policies/versions", headers=_auth(actor)).status_code == 403
    assert db.query(nc_policy_version).count() == 0


def test_everyone_reads_the_current_policy(client, db):
    admin = _user(db, HR_ADMIN)
    employee = _user(db, EMPLOYEE)
    _edit(client, admin)
    current = client.get("/api/1.0/policies/current", headers=_auth(employee))
    assert current.status_code == 200
    body = current.json()
    assert body["origin"] == "nucleus" and body["can_manage"] is False and "24 days" in body["text"]
    assert client.get("/api/1.0/policies/current", headers=_auth(admin)).json()["can_manage"] is True
    file = client.get("/api/1.0/policies/current/file?download=1", headers=_auth(employee))
    assert file.status_code == 200 and b"24 days" in file.content


def test_upload_replaces_the_policy_with_a_word_file(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    _edit(client, admin)
    response = client.post(
        "/api/1.0/policies/upload",
        data={"title": "Handbook 2027", "note": "new year"},
        files={"file": ("handbook.docx", _docx("Earned leave is 30 days from 2027."),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        headers=_auth(admin),
    )
    assert response.status_code == 201, response.text
    assert response.json()["version_number"] == 2 and response.json()["source"] == "upload"
    record = db.query(nc_leave_policy_document).one()
    assert "30 days" in record.extracted_text
    current = db.query(nc_policy_version).filter(nc_policy_version.is_current.is_(True)).one()
    assert current.version_number == 2


def test_unsupported_upload_is_refused(client, db):
    admin = _user(db, HR_ADMIN)
    response = client.post(
        "/api/1.0/policies/upload",
        files={"file": ("notes.txt", b"hello", "text/plain")},
        headers=_auth(admin),
    )
    assert response.status_code == 422
    assert "PDF or Word" in str(response.json())
    # The endpoint rolls the request back, which in this test also undoes the test's own
    # table setup on the shared savepoint session, so the row count is not re-read here.


def test_restore_makes_an_old_version_current_again_as_a_new_version(client, db):
    admin = _user(db, ORGANIZATION_ADMIN)
    first = _edit(client, admin, body="# Leave\nOld rule: 20 days.").json()
    _edit(client, admin, body="# Leave\nNew rule: 24 days.")
    restored = client.post(f"/api/1.0/policies/versions/{first['version_id']}/restore", json={}, headers=_auth(admin))
    assert restored.status_code == 200, restored.text
    assert restored.json()["version_number"] == 3 and restored.json()["source"] == "restore"
    assert "20 days" in db.query(nc_leave_policy_document).one().extracted_text
    history = client.get("/api/1.0/policies/versions", headers=_auth(admin)).json()["versions"]
    assert [v["version_number"] for v in history] == [3, 2, 1]
    assert [v["is_current"] for v in history] == [True, False, False]


def test_employees_open_only_the_current_version_through_document_links(client, db):
    admin = _user(db, HR_ADMIN)
    employee = _user(db, EMPLOYEE)
    old = _edit(client, admin, body="# Leave\nOld.").json()
    new = _edit(client, admin, body="# Leave\nNew.").json()
    assert client.get(f"/api/1.0/leaves/policy-documents/{new['file_id']}/file", headers=_auth(employee)).status_code == 200
    assert client.get(f"/api/1.0/leaves/policy-documents/{old['file_id']}/file", headers=_auth(employee)).status_code == 404
    assert client.get(f"/api/1.0/leaves/policy-documents/{old['file_id']}/file", headers=_auth(admin)).status_code == 200
    listing = client.get("/api/1.0/leaves/policy-documents", headers=_auth(employee))
    assert listing.status_code == 200 and listing.json()[0]["file_id"] == new["file_id"]


def test_numbered_policy_text_is_split_into_small_sections():
    text = (
        "Bespoke HR Policy\n5. Attendance and work from home\n"
        "5.1 Office days: At least 3 days a week.\n"
        "5.2 Work from home: Up to 2 days a week.\n"
        "5.3 Late arrival: Arriving after 10:30 three times in a month counts as half a day of leave.\n"
    )
    passages = text_passages(text)
    late = [p for p in passages if "Late arrival" in p["text"]]
    assert len(late) == 1 and late[0]["section"] == "5.3 Late arrival"
    assert all(len(p["text"]) <= 1200 for p in text_passages("x " * 3000))
