import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import ValidationError

from endpoints.bankDetails import getAllBankDetails
from endpoints.contactinfo import getcontactInfo
from endpoints.employeeDocument import downloadEmployeeDocument
from endpoints.familyDetails import updateFamilyDetails
from endpoints.nominee import addNominee
from models.bankDetails import nc_BankDetails
from models.employeeDetails import nc_EmployeeDetails
from models.employeeDocument import nc_EmployeeDocument
from models.familyDetails import nc_FamilyDetails
from models.nominee import nc_Nominee
from models.user import nc_user
from schemas.bankDetails import BankCreate
from schemas.employeeDetails import EmployeeCreate
from schemas.nominee import NomineeCreate
from services.personal_info import (
    assert_can_access_employee,
    assert_guardian,
    assert_nominee_share,
    bank_to_dict,
    build_full_name,
    decrypt_secret,
    encrypt_secret,
    mask_identifier,
    resolve_employee,
)


class FakeQuery:
    def __init__(self, session, model):
        self.session = session
        self.model = model

    def filter(self, *args, **kwargs):
        return self

    def join(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        value = self.session.values.get(self.model)
        if isinstance(value, list):
            return value[0] if value else None
        return value

    def all(self):
        value = self.session.values.get(self.model)
        if value is None:
            return []
        if isinstance(value, list):
            return list(value)
        return [value]


class FakeSession:
    def __init__(self, values):
        self.values = values
        self.added = []

    def query(self, model):
        return FakeQuery(self, model)

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        return None

    def refresh(self, obj):
        return None

    def rollback(self):
        return None

    def flush(self):
        return None


def test_build_full_name_skips_empty_middle():
    assert build_full_name("Ada", None, "Lovelace") == "Ada Lovelace"
    assert build_full_name("Ada", "  ", "Lovelace") == "Ada Lovelace"


def test_mask_keeps_last_four():
    assert mask_identifier("001234567890") == "********7890"
    assert mask_identifier(None) is None


def test_encrypt_roundtrip(monkeypatch):
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    token = encrypt_secret("234567890123")
    assert token.startswith("gAAAA")
    assert decrypt_secret(token) == "234567890123"
    assert decrypt_secret("001234567890") == "001234567890"


def test_missing_profile_is_404_not_500():
    user_id = str(uuid.uuid4())
    db = FakeSession({nc_EmployeeDetails: None})
    with pytest.raises(HTTPException) as caught:
        resolve_employee({"member_id": user_id}, db, None)
    assert caught.value.status_code == 404

    with pytest.raises(HTTPException) as caught:
        getcontactInfo(employee_code=None, current_user={"member_id": user_id}, db=db)
    assert caught.value.status_code == 404


def test_family_update_keeps_tid():
    user_id = uuid.uuid4()
    job_code = uuid.uuid4()
    family_id = uuid.uuid4()
    employee = SimpleNamespace(job_code=job_code, user_id=user_id, employee_code=7, deleted=False)
    family = SimpleNamespace(
        tid=family_id,
        job_code=job_code,
        full_name="Old Name",
        relation_type="Father",
        dob=date(1970, 1, 1),
        gender="Male",
        dependent=False,
        phone=None,
        occupation=None,
        address=None,
        deleted=False,
        updated_by=None,
        update_time=None,
    )
    db = FakeSession({nc_EmployeeDetails: employee, nc_FamilyDetails: family})
    from schemas.familyDetails import FamilyUpdate

    result = updateFamilyDetails(
        familyDetails=FamilyUpdate(tid=family_id, full_name="New Name"),
        employee_code=None,
        current_user={"member_id": str(user_id)},
        db=db,
    )
    assert family.tid == family_id
    assert family.full_name == "New Name"
    assert result["fd_id"] == str(family_id)
    assert not any(isinstance(row, nc_FamilyDetails) for row in db.added)


def test_hr_bank_list_masks_account():
    bank = SimpleNamespace(
        tid=uuid.uuid4(),
        employee_code=4,
        job_code=uuid.uuid4(),
        bankName="Example Bank",
        accountNumber="001234567890",
        ifsc="HDFC0001234",
        branch_name="Main",
        account_type="savings",
        account_holder_name="Ada Lovelace",
        pan_number="ABCDE1234F",
        uan_number="123456789012",
        deleted=False,
    )
    recruiter = SimpleNamespace(user_id=uuid.uuid4(), accessLevel=2, deleted=False)
    with pytest.raises(HTTPException) as refused:  # C-01: Recruiter has no access
        getAllBankDetails(current_user={"member_id": str(recruiter.user_id)},
                          db=FakeSession({nc_user: recruiter, nc_BankDetails: [bank]}))
    assert refused.value.status_code == 403
    user = SimpleNamespace(user_id=uuid.uuid4(), accessLevel=5, deleted=False)
    db = FakeSession({nc_user: user, nc_BankDetails: [bank]})
    result = getAllBankDetails(current_user={"member_id": str(user.user_id)}, db=db)
    account = result["bankDetails"][0]["accountNumber"]
    assert account.endswith("7890")
    assert "001234" not in account
    assert result["bankDetails"][0]["pan_number"].endswith("234F")
    masked = bank_to_dict(bank, mask=True)
    assert masked["accountNumber"] == "********7890"


def test_nominee_share_cannot_exceed_100():
    with pytest.raises(HTTPException) as caught:
        assert_nominee_share([60], 50)
    assert caught.value.status_code == 409
    assert_nominee_share([60], 40)

    user_id = uuid.uuid4()
    job_code = uuid.uuid4()
    employee = SimpleNamespace(job_code=job_code, user_id=user_id, employee_code=3, deleted=False)
    family = SimpleNamespace(tid=uuid.uuid4(), job_code=job_code, dob=date(1990, 1, 1), deleted=False)
    existing = SimpleNamespace(
        tid=uuid.uuid4(),
        job_code=job_code,
        family_tid=uuid.uuid4(),
        scheme="PF",
        share_percent=60,
        deleted=False,
    )
    db = FakeSession({
        nc_EmployeeDetails: employee,
        nc_FamilyDetails: family,
        nc_Nominee: [existing],
    })
    with pytest.raises(HTTPException) as caught:
        addNominee(
            payload=NomineeCreate(family_tid=family.tid, scheme="PF", share_percent=50),
            employee_code=None,
            current_user={"member_id": str(user_id)},
            db=db,
        )
    assert caught.value.status_code == 409


def test_guardian_required_for_minor():
    with pytest.raises(HTTPException) as caught:
        assert_guardian(date.today().replace(year=date.today().year - 10), None)
    assert caught.value.status_code == 422
    assert_guardian(date(1980, 1, 1), None)


def test_document_download_rejects_other_employee():
    owner = uuid.uuid4()
    caller = uuid.uuid4()
    document = SimpleNamespace(
        tid=uuid.uuid4(),
        employee_code=9,
        file_path="uploads/employees/9/documents/file.pdf",
        content_type="application/pdf",
        original_name="file.pdf",
        deleted=False,
    )
    employee = SimpleNamespace(user_id=owner, employee_code=9, deleted=False)
    user = SimpleNamespace(user_id=caller, accessLevel=1, deleted=False)
    db = FakeSession({
        nc_EmployeeDocument: document,
        nc_EmployeeDetails: employee,
        nc_user: user,
    })
    with pytest.raises(HTTPException) as caught:
        downloadEmployeeDocument(
            document_id=document.tid,
            current_user={"member_id": str(caller)},
            db=db,
        )
    assert caught.value.status_code == 403

    assert_can_access_employee({"member_id": str(owner)}, db, employee)


def test_closed_sets_and_ifsc():
    with pytest.raises(ValidationError):
        EmployeeCreate(
            firstName="Ada",
            lastName="Lovelace",
            dob=date(1990, 1, 1),
            gender="Male",
            bloodGroup="O+",
            maritalStatus="Married",
            nationality="India",
        )
    with pytest.raises(ValidationError):
        BankCreate(
            bankName="Example",
            accountNumber="123456789",
            ifsc="bad",
            account_type="savings",
            account_holder_name="Ada",
        )
    created = EmployeeCreate(
        firstName="Ada",
        lastName="Lovelace",
        dob=date(1990, 1, 1),
        gender="Female",
        bloodGroup="O+",
        maritalStatus="Married",
        nationality="india",
        marriageDate=date(2015, 6, 1),
    )
    assert created.nationality == "India"
