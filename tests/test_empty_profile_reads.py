"""A new employee with no photo or contact details yet is a normal state, not an error.

The profile pages load both on every visit; a 404 for "nothing saved yet" put a failed-request
error in the browser console for every new employee. Missing employees are still 404 and the
access rules are unchanged. Runs on nucleus_alembic_scratch (fixtures from test_file_storage).
"""

import pytest

import security
from models.contactinfo import nc_ContactDetails
from tests.test_file_storage import PNG, _auth, _person, client, db, root  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def contact_table(db):
    nc_ContactDetails.__table__.create(db.connection(), checkfirst=True)


def test_no_photo_yet_is_204_without_a_body(db, client):
    owner, _ = _person(db, security.EMPLOYEE)
    response = client.get("/api/1.0/profilePhoto", headers=_auth(owner))
    assert response.status_code == 204
    assert response.content == b""


def test_photo_still_404_for_an_unknown_employee_and_200_once_uploaded(db, client):
    owner, _ = _person(db, security.EMPLOYEE)
    hr, _ = _person(db, security.HR_ADMIN, "Hema")
    missing = client.get("/api/1.0/profilePhoto", params={"employee_code": 999_999_991}, headers=_auth(hr))
    assert missing.status_code == 404
    client.post("/api/1.0/uploadProfilePhoto", headers=_auth(owner), files={"file": ("me.png", PNG, "image/png")})
    assert client.get("/api/1.0/profilePhoto", headers=_auth(owner)).content == PNG


def test_no_contact_details_yet_is_200_with_null(db, client):
    owner, profile = _person(db, security.EMPLOYEE)
    response = client.get("/api/1.0/getcontactInfo", headers=_auth(owner))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["contactInfo"] is None
    assert body["job_code"] == str(profile.job_code)


def test_contact_rules_for_other_employees_are_unchanged(db, client):
    _, profile = _person(db, security.EMPLOYEE)
    intruder, _ = _person(db, security.EMPLOYEE, "Other")
    other = {"employee_code": profile.employee_code}
    assert client.get("/api/1.0/getcontactInfo", params=other, headers=_auth(intruder)).status_code == 403
    hr, _ = _person(db, security.HR_ADMIN, "Hema")
    assert client.get("/api/1.0/getcontactInfo", params={"employee_code": 999_999_992}, headers=_auth(hr)).status_code == 404
