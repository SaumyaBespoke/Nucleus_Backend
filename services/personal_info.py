import logging
import os
from datetime import date, datetime, timezone
from typing import Optional
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

import security

logger = logging.getLogger(__name__)

# Who may read or change another employee's profile records, including bank,
# identification and documents. One rule for the REST API and the AI tools.
# Recruiters are deliberately excluded; every employee reaches only their own records.
EMPLOYEE_RECORD_EDITORS = (security.HR_ADMIN, security.ORGANIZATION_ADMIN)
# Identification numbers shown masked (last 4 characters) unless the full value is essential.
MASKED_ID_TYPES = ("AADHAAR", "PAN")
from models.bankDetails import nc_BankDetails
from models.contactinfo import nc_ContactDetails
from models.employeeDetails import nc_EmployeeDetails
from models.employeeDocument import nc_EmployeeDocument
from models.identificationDetails import nc_Identification
from models.profileChange import nc_ProfileChange
from models.user import nc_user
from schemas.lookups import age_years


ADDRESS_FIELDS = (
    "address_line1",
    "address_line2",
    "city",
    "state",
    "country",
    "postal_code",
)


def actor_id(current_user: dict) -> UUID:
    return UUID(str(current_user["member_id"]))


def not_deleted(column):
    return or_(column.is_(False), column.is_(None))


def build_full_name(first, middle, last) -> str:
    parts = []
    for value in (first, middle, last):
        if value is None:
            continue
        text = str(value).strip()
        if text and text.lower() != "none":
            parts.append(text)
    return " ".join(parts)[:200]


def mask_identifier(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    if text == "":
        return text
    if len(text) <= 4:
        return "*" * len(text)
    return ("*" * (len(text) - 4)) + text[-4:]


def _fernet() -> Fernet:
    key = os.getenv("DATA_ENCRYPTION_KEY")
    # The setting's name and state are logged, never sent to the client.
    if not key:
        logger.error("DATA_ENCRYPTION_KEY is not configured")
        raise HTTPException(status_code=500, detail="Secure data storage is unavailable")
    try:
        return Fernet(key.strip().encode())
    except Exception:
        logger.error("DATA_ENCRYPTION_KEY is invalid")
        raise HTTPException(status_code=500, detail="Secure data storage is unavailable")


def is_encrypted(value: str) -> bool:
    return value.startswith("gAAAA")


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return value
    if not is_encrypted(value):
        return value
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        raise HTTPException(status_code=500, detail="Stored value could not be decrypted")


def assign_secret(instance, field: str, plaintext: str) -> bool:
    if decrypt_secret(getattr(instance, field)) == plaintext:
        return False
    setattr(instance, field, encrypt_secret(plaintext))
    return True


def track(instance, field: str, value, changed: list) -> None:
    if getattr(instance, field) != value:
        setattr(instance, field, value)
        changed.append(field)


def finalize_update(instance, changed: list, actor: UUID, entity: str, record_id, db: Session) -> None:
    if not changed:
        return
    instance.updated_by = actor
    instance.update_time = datetime.now(timezone.utc)
    record_change(db, entity, record_id, changed, actor)


def record_change(db: Session, entity: str, record_id, fields: list, actor: UUID) -> None:
    if not fields:
        return
    db.add(nc_ProfileChange(
        entity=entity,
        record_id=str(record_id),
        changed_fields=list(fields),
        actor=actor,
    ))


def resolve_employee(current_user: dict, db: Session, employee_code: Optional[int] = None) -> nc_EmployeeDetails:
    if employee_code is not None:
        security.require_roles(current_user, db, EMPLOYEE_RECORD_EDITORS)
        employee = (
            db.query(nc_EmployeeDetails)
            .filter(
                nc_EmployeeDetails.employee_code == employee_code,
                not_deleted(nc_EmployeeDetails.deleted),
            )
            .first()
        )
    else:
        employee = (
            db.query(nc_EmployeeDetails)
            .filter(
                nc_EmployeeDetails.user_id == actor_id(current_user),
                not_deleted(nc_EmployeeDetails.deleted),
            )
            .first()
        )
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee profile not found")
    return employee


OWN_SENSITIVE_RECORD = (
    "Your own {what} cannot be changed by self-service. Another HR Admin or Super Admin "
    "updates it through the HR records process."
)


def require_editor_for_other(current_user: dict, db: Session, employee: nc_EmployeeDetails, what: str) -> None:
    """Sensitive writes (bank, government IDs, broad personal details): an HR Admin or Super
    Admin acting on ANOTHER employee. Holding the role grants no extra rights on one's own record.
    """
    if employee.user_id is not None and str(employee.user_id) == str(current_user.get("member_id")):
        raise HTTPException(status_code=403, detail=OWN_SENSITIVE_RECORD.format(what=what))
    security.require_roles(current_user, db, EMPLOYEE_RECORD_EDITORS)


def assert_can_access_employee(current_user: dict, db: Session, employee: nc_EmployeeDetails) -> None:
    if str(employee.user_id) == str(current_user["member_id"]):
        return
    security.require_roles(current_user, db, EMPLOYEE_RECORD_EDITORS)


def owned_row(db: Session, model, tid: UUID, employee: nc_EmployeeDetails, label: str):
    row = (
        db.query(model)
        .filter(model.tid == tid, not_deleted(model.deleted))
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"{label} not found")
    if row.job_code != employee.job_code:
        raise HTTPException(status_code=403, detail="Not allowed to update this record")
    return row


def work_email_for(db: Session, employee: nc_EmployeeDetails) -> Optional[str]:
    user = db.query(nc_user).filter(nc_user.user_id == employee.user_id).first()
    if user is None:
        return None
    return user.emailID


def iso(value):
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def copy_current_to_permanent(values: dict) -> dict:
    if not values.get("same_as_current"):
        return values
    copied = dict(values)
    for field in ADDRESS_FIELDS:
        copied[f"permanent_{field}"] = copied.get(f"current_{field}")
    return copied


def addresses_match(row) -> bool:
    for field in ADDRESS_FIELDS:
        if getattr(row, f"current_{field}") != getattr(row, f"permanent_{field}"):
            return False
    return True


def assert_nominee_share(existing_shares: list[int], new_share: int) -> None:
    if sum(existing_shares) + new_share > 100:
        raise HTTPException(
            status_code=409,
            detail="Nominee share for this scheme cannot exceed 100",
        )


def assert_guardian(dob: date | None, guardian_name: Optional[str]) -> None:
    years = age_years(dob)
    if years is not None and years < 18 and not (guardian_name and guardian_name.strip()):
        raise HTTPException(
            status_code=422,
            detail="Guardian is required when the family member is under 18",
        )


def require_expiry(id_type: str, expiry) -> None:
    if id_type in ("PASSPORT", "DRIVING_LICENCE") and expiry is None:
        raise HTTPException(status_code=422, detail="expiry_date is required for this id type")


def profile_completeness(db: Session, employee: nc_EmployeeDetails) -> dict:
    checks = {
        "first_name": bool(employee.first_name),
        "last_name": bool(employee.last_name),
        "dob": employee.dob is not None,
        "gender": bool(employee.gender),
        "blood_group": bool(employee.blood_group),
        "marital_status": bool(employee.marital_status),
        "nationality": bool(employee.nationality),
        "contact": db.query(nc_ContactDetails).filter(
            nc_ContactDetails.job_code == employee.job_code,
            not_deleted(nc_ContactDetails.deleted),
        ).first() is not None,
        "emergency_contact": _has_row(db, "emergency", employee),
        "bank": db.query(nc_BankDetails).filter(
            nc_BankDetails.job_code == employee.job_code,
            not_deleted(nc_BankDetails.deleted),
        ).first() is not None,
        "pan": _has_id(db, employee, "PAN"),
        "aadhaar": _has_id(db, employee, "AADHAAR"),
    }
    missing = [key for key, present in checks.items() if not present]
    percent = round(100 * (len(checks) - len(missing)) / len(checks))
    return {"status": "success", "percent": percent, "missing": missing}


def _has_id(db: Session, employee: nc_EmployeeDetails, id_type: str) -> bool:
    return db.query(nc_Identification).filter(
        nc_Identification.job_code == employee.job_code,
        nc_Identification.id_type == id_type,
        not_deleted(nc_Identification.deleted),
    ).first() is not None


def _has_row(db: Session, kind: str, employee: nc_EmployeeDetails) -> bool:
    from models.emergencyContact import nc_EmergencyContact
    return db.query(nc_EmergencyContact).filter(
        nc_EmergencyContact.job_code == employee.job_code,
        not_deleted(nc_EmergencyContact.deleted),
    ).first() is not None


def bank_to_dict(bank: nc_BankDetails, mask: bool = True) -> dict:
    """Bank details for an API response; account, PAN and UAN are masked by default."""
    account = decrypt_secret(bank.accountNumber)
    pan = bank.pan_number
    uan = bank.uan_number
    if mask:
        account = mask_identifier(account)
        pan = mask_identifier(pan)
        uan = mask_identifier(uan)
    return {
        "tid": str(bank.tid),
        "employee_code": bank.employee_code,
        "job_code": str(bank.job_code),
        "bankName": bank.bankName,
        "accountNumber": account,
        "ifsc": bank.ifsc,
        "branch_name": bank.branch_name,
        "account_type": bank.account_type,
        "account_holder_name": bank.account_holder_name,
        "pan_number": pan,
        "uan_number": uan,
    }


def identification_to_dict(row: nc_Identification) -> dict:
    number = row.id_number
    if row.id_type == "AADHAAR":
        number = decrypt_secret(number)
    if row.id_type in MASKED_ID_TYPES:
        number = mask_identifier(number)
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "id_type": row.id_type,
        "id_number": number,
        "issue_date": iso(row.issue_date),
        "expiry_date": iso(row.expiry_date),
        "issuing_authority": row.issuing_authority,
        "id_proof_flag": bool(row.id_proof_flag),
    }


def owned_document(db: Session, employee: nc_EmployeeDetails, document_id: UUID, document_type: str) -> nc_EmployeeDocument:
    document = (
        db.query(nc_EmployeeDocument)
        .filter(
            nc_EmployeeDocument.tid == document_id,
            nc_EmployeeDocument.job_code == employee.job_code,
            nc_EmployeeDocument.document_type == document_type,
            not_deleted(nc_EmployeeDocument.deleted),
        )
        .first()
    )
    if document is None:
        raise HTTPException(status_code=400, detail="document_id is not a valid document for this employee")
    return document
