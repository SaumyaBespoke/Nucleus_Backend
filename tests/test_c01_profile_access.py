"""C-01: who may read or change another employee's sensitive profile records.

HR Admin (5) and Super Admin (3) may; Recruiter (2) and Employee (1) may not. Everyone
reaches their own records. Same rule over REST and the AI tools. Bank account, PAN,
UAN and Aadhaar are masked in responses by default.

Runs on nucleus_alembic_scratch through the shared rolled-back ``postgres_db``.
"""

import itertools
import json

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import text

import security
from database import get_db
from main import app
from models.bankDetails import nc_BankDetails
from models.employeeDetails import nc_EmployeeDetails
from models.identificationDetails import nc_Identification
from models.user import nc_user
from security import create_jwt_token
from services.ai.employee.tools import employee_tools
from services.personal_info import EMPLOYEE_RECORD_EDITORS, encrypt_secret

_CODES = itertools.count(950000)
ACCOUNT, PAN, UAN, AADHAAR = "001234567890", "ABCDE1234F", "100200300400", "234567890123"
ALLOWED = [security.HR_ADMIN, security.ORGANIZATION_ADMIN]
DENIED = [security.EMPLOYEE, security.RECRUITER]


@pytest.fixture
def db(postgres_db, monkeypatch):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    from models.contactinfo import nc_ContactDetails
    from models.education import nc_Education
    from models.emergencyContact import nc_EmergencyContact
    from models.employeeDocument import nc_EmployeeDocument
    from models.familyDetails import nc_FamilyDetails
    from models.leave_notification import nc_leave_outbox, nc_notification
    from models.nominee import nc_Nominee
    from models.onlinePresence import nc_OnlinePresence
    from models.previousEmployment import nc_PreviousEmployment
    from models.profileChange import nc_ProfileChange

    connection = postgres_db.connection()
    for model in (nc_BankDetails, nc_Identification, nc_ProfileChange, nc_ContactDetails, nc_Education,
                  nc_EmergencyContact, nc_EmployeeDocument, nc_FamilyDetails, nc_Nominee, nc_OnlinePresence,
                  nc_PreviousEmployment, nc_leave_outbox, nc_notification):
        model.__table__.create(connection, checkfirst=True)
    postgres_db.commit()  # keep setup rows if a refused request rolls the session back
    return postgres_db


@pytest.fixture
def client(db):
    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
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
    db.flush()
    return login, profile


def _sensitive_records(db, profile):
    db.add(nc_BankDetails(employee_code=profile.employee_code, job_code=profile.job_code, bankName="Example Bank",
                          accountNumber=encrypt_secret(ACCOUNT), ifsc="HDFC0001234", pan_number=PAN,
                          uan_number=UAN, deleted=False))
    db.add(nc_Identification(employee_code=profile.employee_code, job_code=profile.job_code, id_type="AADHAAR",
                             id_number=encrypt_secret(AADHAAR), deleted=False))
    db.add(nc_Identification(employee_code=profile.employee_code, job_code=profile.job_code, id_type="PAN",
                             id_number=PAN, deleted=False))
    db.commit()


def _auth(login):
    return {"Authorization": f"Bearer {create_jwt_token(login.emailID, str(login.user_id))}"}


def _assert_masked(bank_rows, id_rows):
    bank = bank_rows[0]
    assert bank["accountNumber"] == "********7890"
    assert bank["pan_number"] == "******234F" and bank["uan_number"] == "********0400"
    numbers = {row["id_type"]: row["id_number"] for row in id_rows}
    assert numbers == {"AADHAAR": "********0123", "PAN": "******234F"}
    rendered = json.dumps([bank_rows, id_rows])
    for full in (ACCOUNT, PAN, UAN, AADHAAR):
        assert full not in rendered


def test_the_rule_is_hr_admin_and_super_admin():
    assert set(EMPLOYEE_RECORD_EDITORS) == {security.HR_ADMIN, security.ORGANIZATION_ADMIN}


@pytest.mark.parametrize("level", ALLOWED)
def test_hr_admin_and_super_admin_read_and_edit_another_employees_records_masked(db, client, level):
    actor, _ = _person(db, level, "Admin")
    _, target = _person(db, security.EMPLOYEE)
    _sensitive_records(db, target)
    other = {"employee_code": target.employee_code}

    bank = client.get("/api/1.0/getBankDetails", params=other, headers=_auth(actor))
    ids = client.get("/api/1.0/getIdentification", params=other, headers=_auth(actor))
    assert bank.status_code == 200 and ids.status_code == 200
    _assert_masked(bank.json()["bankDetails"], ids.json()["identification"])

    listing = client.get("/api/1.0/getAllBankDetails", headers=_auth(actor))
    assert listing.status_code == 200 and ACCOUNT not in listing.text

    updated = client.put("/api/1.0/updatePersonalDetails", params=other, json={"bloodGroup": "O+"},
                         headers=_auth(actor))
    assert updated.status_code == 200, updated.text
    db.refresh(target)
    assert target.blood_group == "O+"


@pytest.mark.parametrize("level", DENIED)
def test_recruiter_and_employee_cannot_reach_another_employees_records(db, client, level):
    actor, _ = _person(db, level, "Actor")
    _, target = _person(db, security.EMPLOYEE)
    _sensitive_records(db, target)
    other = {"employee_code": target.employee_code}

    for path in ("/api/1.0/getBankDetails", "/api/1.0/getIdentification", "/api/1.0/getEducation",
                 "/api/1.0/getNominees", "/api/1.0/employeeDocuments"):
        response = client.get(path, params=other, headers=_auth(actor))
        assert response.status_code == 403, (path, response.text)
        assert ACCOUNT not in response.text and AADHAAR not in response.text
    assert client.get("/api/1.0/getAllBankDetails", headers=_auth(actor)).status_code == 403
    changed = client.put("/api/1.0/updatePersonalDetails", params=other, json={"bloodGroup": "O+"},
                         headers=_auth(actor))
    assert changed.status_code == 403
    db.refresh(target)
    assert target.blood_group != "O+"


@pytest.mark.parametrize("level", [security.EMPLOYEE, security.RECRUITER, security.HR_ADMIN, security.ORGANIZATION_ADMIN])
def test_everyone_reads_their_own_records_masked(db, client, level):
    me, profile = _person(db, level, "Self")
    _sensitive_records(db, profile)
    bank = client.get("/api/1.0/getBankDetails", headers=_auth(me))
    ids = client.get("/api/1.0/getIdentification", headers=_auth(me))
    assert bank.status_code == 200 and ids.status_code == 200
    _assert_masked(bank.json()["bankDetails"], ids.json()["identification"])


@pytest.mark.parametrize("level, allowed", [(security.EMPLOYEE, False), (security.RECRUITER, False),
                                            (security.HR_ADMIN, True), (security.ORGANIZATION_ADMIN, True)])
def test_ai_tools_follow_the_same_rule(db, level, allowed):
    actor, _ = _person(db, level, "Asker")
    _, target = _person(db, security.EMPLOYEE, "Target")
    db.commit()
    tools = {t.name: t for t in employee_tools({"member_id": str(actor.user_id)}, db)}

    for name in ("view_employee_profile", "read_profile_completeness"):
        result = json.loads(tools[name].invoke({"employee_code": target.employee_code}))
        if allowed:
            assert "error" not in result, (name, result)
        else:
            assert result == {"error": "Access denied"}, (name, result)
    profile = json.loads(tools["view_employee_profile"].invoke({"employee_code": target.employee_code}))
    for full in (ACCOUNT, PAN, AADHAAR):
        assert full not in json.dumps(profile)
