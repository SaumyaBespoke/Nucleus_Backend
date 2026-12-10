"""Original HR policy document: every signed-in user can view and download it; only HR
Admin synchronizes it and only HR / Super Admin change it.

Reproduces the reported "policy document does not exist": the assistant's reply clean-up
removed the version id from /leaves/policy-documents/nucleus-<id>/file links, leaving
"nucleus-". Uses the Google Drive storage fake from test_policy_storage, like the real setup
(a PDF uploaded in Nucleus and stored in Google Drive). Runs on nucleus_alembic_scratch.
"""

import pytest

from services.ai.reply_cleanup import strip_internal_ids
from security import EMPLOYEE, HR_ADMIN, ORGANIZATION_ADMIN, PAYROLL_ADMIN, RECRUITER
from tests.test_policy_storage import (  # noqa: F401  (fixtures)
    DRIVE,
    POLICY_PDF,
    _auth,
    _record,
    _upload,
    _user,
    client,
    clouds,
    db,
)

DOCS = "/api/1.0/leaves/policy-documents"


@pytest.fixture
def published(client, db, clouds):
    """HR Admin uploads the policy PDF (stored in Google Drive); returns its file id."""
    response = _upload(client, _user(db, HR_ADMIN), provider=DRIVE)
    assert response.status_code == 201, response.text
    return response.json()["file_id"]


# ---- root cause: reply clean-up kept the link intact ---------------------------------------


def test_reply_cleanup_keeps_the_policy_link_and_still_hides_other_ids():
    file_id = "nucleus-3613a648-adc6-40d2-9c30-028241566979"
    reply = (
        f"View the policy: {DOCS}/{file_id}/file\n"
        f"Download it: {DOCS}/{file_id}/download\n"
        "Your request 7592f9ab-1111-4222-8333-944455556666 was saved."
    )
    cleaned = strip_internal_ids(reply)
    assert f"{DOCS}/{file_id}/file" in cleaned and f"{DOCS}/{file_id}/download" in cleaned
    assert "7592f9ab" not in cleaned


# ---- every signed-in user views and downloads the original PDF -----------------------------


@pytest.mark.parametrize("level", [EMPLOYEE, HR_ADMIN, ORGANIZATION_ADMIN, RECRUITER, PAYROLL_ADMIN])
def test_every_role_views_and_downloads_the_original_pdf(client, db, published, level):
    reader = _auth(_user(db, level))
    view = client.get(f"{DOCS}/{published}/file", headers=reader)
    assert view.status_code == 200, view.text
    assert view.headers["content-type"] == "application/pdf"
    assert view.headers["content-disposition"].startswith("inline;")
    assert view.content == POLICY_PDF
    download = client.get(f"{DOCS}/{published}/download", headers=reader)
    assert download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment;")
    assert 'filename="HR Policy.pdf"' in download.headers["content-disposition"]
    assert download.content == POLICY_PDF
    # The HR Policies page route serves the same file, and its name and date for display.
    assert client.get("/api/1.0/policies/current/file?download=1", headers=reader).content == POLICY_PDF
    current = client.get("/api/1.0/policies/current", headers=reader).json()
    assert current["title"] == "HR Policy" and current["created_at"] and current["has_file"] is True
    assert current["text"].strip()  # synchronized policy content is readable too


def test_links_already_damaged_in_saved_replies_open_the_current_policy(client, db, published):
    employee = _auth(_user(db, EMPLOYEE))
    for kind in ("file", "download"):
        response = client.get(f"{DOCS}/nucleus-/{kind}", headers=employee)
        assert response.status_code == 200 and response.content == POLICY_PDF


def test_unauthenticated_requests_are_refused(client, published):
    for path in (f"{DOCS}/{published}/file", f"{DOCS}/{published}/download", "/api/1.0/policies/current/file"):
        assert client.get(path).status_code in (401, 403)


# ---- clear errors for missing documents ----------------------------------------------------


def test_no_published_policy_gives_a_clear_message(client, db, clouds):
    employee = _auth(_user(db, EMPLOYEE))
    response = client.get(f"{DOCS}/nucleus-/file", headers=employee)
    assert response.status_code == 404
    assert response.json()["message"] == "No policy file has been published in Nucleus yet."


def test_unknown_and_replaced_versions_give_clear_messages(client, db, published, clouds):
    employee = _auth(_user(db, EMPLOYEE))
    unknown = client.get(f"{DOCS}/nucleus-00000000-0000-4000-8000-000000000000/file", headers=employee)
    assert unknown.status_code == 404
    assert unknown.json()["message"].startswith("This policy link is not valid.")
    _upload(client, _user(db, HR_ADMIN), provider=DRIVE, name="HR Policy v2.pdf")  # replaces version 1
    old = client.get(f"{DOCS}/{published}/file", headers=employee)
    assert old.status_code == 404
    assert old.json()["message"].startswith("This policy version has been replaced.")


def test_a_file_missing_from_storage_is_reported_plainly(client, db, published, clouds):
    record = _record(db)
    assert record.drive_file_id == published
    for item in clouds.drive.files_by_id.values():
        item["trashed"] = True  # someone removed the stored PDF in Google Drive
    response = client.get(f"{DOCS}/{published}/file", headers=_auth(_user(db, EMPLOYEE)))
    assert response.status_code == 404
    assert response.json()["message"] == "The policy file is no longer in storage"


# ---- only HR Admin synchronizes; only HR / Super Admin change ------------------------------


@pytest.mark.parametrize("level", [EMPLOYEE, RECRUITER, PAYROLL_ADMIN, ORGANIZATION_ADMIN])
def test_others_cannot_synchronize(client, db, published, level):
    response = client.post(f"{DOCS}/sync", headers=_auth(_user(db, level)))
    assert response.status_code == 403


def test_hr_admin_may_synchronize(client, db, published, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "endpoints.leaves.synchronize_master_leave_policy",
        lambda db, actor_user_id: calls.append(actor_user_id) or {"status": "unchanged"},
    )
    hr = _user(db, HR_ADMIN)
    response = client.post(f"{DOCS}/sync", headers=_auth(hr))
    assert response.status_code == 200 and response.json() == {"status": "unchanged"}
    assert calls == [hr.user_id]


@pytest.mark.parametrize("level", [EMPLOYEE, RECRUITER, PAYROLL_ADMIN])
def test_others_cannot_upload_edit_restore_or_list_versions(client, db, published, level):
    actor = _auth(_user(db, level))
    assert client.post("/api/1.0/policies/upload", headers=actor, data={"title": "x"},
                       files={"file": ("x.pdf", POLICY_PDF, "application/pdf")}).status_code == 403
    assert client.put("/api/1.0/policies/text", headers=actor,
                      json={"title": "x", "text": "x", "note": "x"}).status_code == 403
    version_id = published.removeprefix("nucleus-")
    assert client.post(f"/api/1.0/policies/versions/{version_id}/restore", headers=actor, json={}).status_code == 403
    assert client.get("/api/1.0/policies/versions", headers=actor).status_code == 403
    assert client.get(f"{DOCS}/{published}/file", headers=actor).status_code == 200  # reading still works
