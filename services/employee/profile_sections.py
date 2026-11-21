"""Own-record profile section writes for family, emergency, education, experience, nominee.

Existing REST endpoints remain the public surface. These helpers always resolve the
signed-in employee's own profile (no employee_code) so chatbot confirmations cannot
target another employee.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from models.education import nc_Education
from models.emergencyContact import nc_EmergencyContact
from models.familyDetails import nc_FamilyDetails
from models.nominee import nc_Nominee
from models.previousEmployment import nc_PreviousEmployment
from services.employee.verification import evidence_verification_status
from services.personal_info import (
    actor_id,
    assert_guardian,
    assert_nominee_share,
    finalize_update,
    iso,
    not_deleted,
    owned_document,
    owned_row,
    record_change,
    resolve_employee,
    track,
)


def _own_employee(db: Session, current_user: dict):
    employee = resolve_employee(current_user, db, None)
    actor = actor_id(current_user)
    if employee.user_id is None or str(employee.user_id) != str(actor):
        raise HTTPException(status_code=403, detail="Not allowed to update this profile")
    return employee, actor


def family_data(row: nc_FamilyDetails) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "full_name": row.full_name,
        "relation_type": row.relation_type,
        "dob": iso(row.dob),
        "gender": row.gender,
        "dependent": bool(row.dependent),
        "phone": row.phone,
        "occupation": row.occupation,
        "address": row.address,
    }


def emergency_data(row: nc_EmergencyContact) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "contact_name": row.contact_name,
        "relationship": row.relationship,
        "phone": row.phone,
        "is_primary": bool(row.is_primary),
    }


def education_data(row: nc_Education) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "institution": row.institution,
        "degree": row.degree,
        "specialization": row.specialization,
        "start_year": row.start_year,
        "end_year": row.end_year,
        "score": row.score,
        "score_type": row.score_type,
        "document_id": str(row.document_id) if row.document_id else None,
        "verification_status": evidence_verification_status(row.document_id),
    }


def experience_data(row: nc_PreviousEmployment) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "employer": row.employer,
        "designation": row.designation,
        "start_date": iso(row.start_date),
        "end_date": iso(row.end_date),
        "currently_working": bool(row.currently_working),
        "location": row.location,
        "document_id": str(row.document_id) if row.document_id else None,
        "verification_status": evidence_verification_status(row.document_id),
    }


def nominee_data(row: nc_Nominee) -> dict:
    return {
        "tid": str(row.tid),
        "employee_code": row.employee_code,
        "job_code": str(row.job_code),
        "family_tid": str(row.family_tid),
        "scheme": row.scheme,
        "share_percent": row.share_percent,
        "guardian_name": row.guardian_name,
    }


def _emergency_rows(db: Session, job_code):
    return (
        db.query(nc_EmergencyContact)
        .filter(nc_EmergencyContact.job_code == job_code, not_deleted(nc_EmergencyContact.deleted))
        .order_by(nc_EmergencyContact.crdate_time.asc())
        .all()
    )


def _clear_primary(rows, except_row=None) -> None:
    for row in rows:
        if except_row is not None and row.tid == except_row.tid:
            continue
        row.is_primary = False


def add_own_family(db: Session, *, current_user: dict, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    created = nc_FamilyDetails(
        employee_code=employee.employee_code,
        job_code=employee.job_code,
        full_name=payload["full_name"],
        relation_type=payload["relation_type"],
        dob=payload["dob"],
        gender=payload["gender"],
        dependent=bool(payload.get("dependent", False)),
        phone=payload.get("phone"),
        occupation=payload.get("occupation"),
        address=payload.get("address"),
        created_by=actor,
        deleted=False,
    )
    db.add(created)
    db.flush()
    record_change(db, "family", created.tid, ["created", "full_name", "relation_type"], actor)
    return family_data(created)


def update_own_family(db: Session, *, current_user: dict, tid: UUID, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_FamilyDetails, tid, employee, "Family record")
    changed: list[str] = []
    for field in (
        "full_name",
        "relation_type",
        "dob",
        "gender",
        "dependent",
        "phone",
        "occupation",
        "address",
    ):
        if field in payload:
            track(current, field, payload[field], changed)
    finalize_update(current, changed, actor, "family", current.tid, db)
    return family_data(current)


def delete_own_family(db: Session, *, current_user: dict, tid: UUID) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_FamilyDetails, tid, employee, "Family record")
    nominee = (
        db.query(nc_Nominee)
        .filter(nc_Nominee.family_tid == current.tid, not_deleted(nc_Nominee.deleted))
        .first()
    )
    if nominee is not None:
        raise HTTPException(status_code=409, detail="Remove nominees before deleting this family member")
    changed: list[str] = []
    track(current, "deleted", True, changed)
    finalize_update(current, changed, actor, "family", current.tid, db)
    return {"tid": str(current.tid), "deleted": True}


def add_own_emergency(db: Session, *, current_user: dict, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    existing = _emergency_rows(db, employee.job_code)
    make_primary = bool(payload.get("is_primary")) or not existing
    if make_primary:
        _clear_primary(existing)
        db.flush()
    created = nc_EmergencyContact(
        employee_code=employee.employee_code,
        job_code=employee.job_code,
        contact_name=payload["contact_name"],
        relationship=payload["relationship"],
        phone=payload["phone"],
        is_primary=make_primary,
        created_by=actor,
        deleted=False,
    )
    db.add(created)
    db.flush()
    record_change(db, "emergency_contact", created.tid, ["created", "contact_name", "phone"], actor)
    return emergency_data(created)


def update_own_emergency(db: Session, *, current_user: dict, tid: UUID, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_EmergencyContact, tid, employee, "Emergency contact")
    if payload.get("is_primary") is True:
        _clear_primary(_emergency_rows(db, employee.job_code), except_row=current)
        db.flush()
    elif payload.get("is_primary") is False and current.is_primary:
        others = [row for row in _emergency_rows(db, employee.job_code) if row.tid != current.tid]
        if not others:
            payload = {k: v for k, v in payload.items() if k != "is_primary"}
    changed: list[str] = []
    for field in ("contact_name", "relationship", "phone", "is_primary"):
        if field in payload:
            track(current, field, payload[field], changed)
    if payload.get("is_primary") is False:
        current.is_primary = False
        db.flush()
        others = [row for row in _emergency_rows(db, employee.job_code) if row.tid != current.tid]
        if others and not any(row.is_primary for row in others):
            others[0].is_primary = True
    finalize_update(current, changed, actor, "emergency_contact", current.tid, db)
    return emergency_data(current)


def delete_own_emergency(db: Session, *, current_user: dict, tid: UUID) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_EmergencyContact, tid, employee, "Emergency contact")
    was_primary = bool(current.is_primary)
    changed: list[str] = []
    track(current, "is_primary", False, changed)
    track(current, "deleted", True, changed)
    db.flush()
    if was_primary:
        remaining = _emergency_rows(db, employee.job_code)
        if remaining:
            remaining[0].is_primary = True
    finalize_update(current, changed, actor, "emergency_contact", current.tid, db)
    return {"tid": str(current.tid), "deleted": True}


def _education_years(start_year: int, end_year, score, score_type) -> None:
    current_year = date.today().year
    for value in (start_year, end_year):
        if value is not None and (value < 1950 or value > current_year + 6):
            raise HTTPException(status_code=422, detail="year is out of range")
    if end_year is not None and end_year < start_year:
        raise HTTPException(status_code=422, detail="end_year cannot be before start_year")
    if (score is None) != (score_type is None):
        raise HTTPException(status_code=422, detail="score and score_type must be provided together")


def add_own_education(db: Session, *, current_user: dict, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    _education_years(
        payload["start_year"],
        payload.get("end_year"),
        payload.get("score"),
        payload.get("score_type"),
    )
    document_id = payload.get("document_id")
    if document_id is not None:
        owned_document(db, employee, document_id, "EDUCATION")
    created = nc_Education(
        employee_code=employee.employee_code,
        job_code=employee.job_code,
        institution=payload["institution"],
        degree=payload["degree"],
        specialization=payload.get("specialization"),
        start_year=payload["start_year"],
        end_year=payload.get("end_year"),
        score=payload.get("score"),
        score_type=payload.get("score_type"),
        document_id=document_id,
        created_by=actor,
        deleted=False,
    )
    db.add(created)
    db.flush()
    record_change(db, "education", created.tid, ["created", "institution", "degree"], actor)
    return education_data(created)


def update_own_education(db: Session, *, current_user: dict, tid: UUID, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_Education, tid, employee, "Education record")
    start_year = payload.get("start_year", current.start_year)
    end_year = payload["end_year"] if "end_year" in payload else current.end_year
    score = payload["score"] if "score" in payload else current.score
    score_type = payload["score_type"] if "score_type" in payload else current.score_type
    _education_years(start_year, end_year, score, score_type)
    if "document_id" in payload and payload["document_id"] is not None:
        owned_document(db, employee, payload["document_id"], "EDUCATION")
    changed: list[str] = []
    for field, value in payload.items():
        track(current, field, value, changed)
    finalize_update(current, changed, actor, "education", current.tid, db)
    return education_data(current)


def delete_own_education(db: Session, *, current_user: dict, tid: UUID) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_Education, tid, employee, "Education record")
    changed: list[str] = []
    track(current, "deleted", True, changed)
    finalize_update(current, changed, actor, "education", current.tid, db)
    return {"tid": str(current.tid), "deleted": True}


def _experience_dates(start_date, end_date, currently_working: bool) -> None:
    if currently_working and end_date is not None:
        raise HTTPException(status_code=422, detail="end_date must be empty when currently_working is true")
    if not currently_working and end_date is None:
        raise HTTPException(status_code=422, detail="end_date is required unless currently_working is true")
    if end_date is not None and end_date < start_date:
        raise HTTPException(status_code=422, detail="end_date cannot be before start_date")


def add_own_previous_employment(db: Session, *, current_user: dict, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    currently = bool(payload.get("currently_working", False))
    end_date = None if currently else payload.get("end_date")
    _experience_dates(payload["start_date"], end_date, currently)
    document_id = payload.get("document_id")
    if document_id is not None:
        owned_document(db, employee, document_id, "EXPERIENCE")
    created = nc_PreviousEmployment(
        employee_code=employee.employee_code,
        job_code=employee.job_code,
        employer=payload["employer"],
        designation=payload["designation"],
        start_date=payload["start_date"],
        end_date=end_date,
        currently_working=currently,
        location=payload.get("location"),
        document_id=document_id,
        created_by=actor,
        deleted=False,
    )
    db.add(created)
    db.flush()
    record_change(
        db,
        "previous_employment",
        created.tid,
        ["created", "employer", "designation"],
        actor,
    )
    return experience_data(created)


def update_own_previous_employment(
    db: Session, *, current_user: dict, tid: UUID, payload: dict
) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_PreviousEmployment, tid, employee, "Employment record")
    currently = payload.get("currently_working", current.currently_working)
    end_date = payload["end_date"] if "end_date" in payload else current.end_date
    start_date = payload.get("start_date", current.start_date)
    if currently:
        end_date = None
        payload = dict(payload)
        payload["end_date"] = None
    _experience_dates(start_date, end_date, currently)
    if "document_id" in payload and payload["document_id"] is not None:
        owned_document(db, employee, payload["document_id"], "EXPERIENCE")
    changed: list[str] = []
    for field, value in payload.items():
        track(current, field, value, changed)
    finalize_update(current, changed, actor, "previous_employment", current.tid, db)
    return experience_data(current)


def delete_own_previous_employment(db: Session, *, current_user: dict, tid: UUID) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_PreviousEmployment, tid, employee, "Employment record")
    changed: list[str] = []
    track(current, "deleted", True, changed)
    finalize_update(current, changed, actor, "previous_employment", current.tid, db)
    return {"tid": str(current.tid), "deleted": True}


def _nominee_shares(db: Session, job_code, scheme: str, exclude: UUID | None = None) -> list[int]:
    rows = (
        db.query(nc_Nominee)
        .filter(
            nc_Nominee.job_code == job_code,
            nc_Nominee.scheme == scheme,
            not_deleted(nc_Nominee.deleted),
        )
        .all()
    )
    if exclude is None:
        return [row.share_percent for row in rows]
    return [row.share_percent for row in rows if row.tid != exclude]


def _nominee_duplicate(db: Session, job_code, family_tid, scheme: str, exclude: UUID | None = None):
    rows = (
        db.query(nc_Nominee)
        .filter(
            nc_Nominee.job_code == job_code,
            nc_Nominee.family_tid == family_tid,
            nc_Nominee.scheme == scheme,
            not_deleted(nc_Nominee.deleted),
        )
        .all()
    )
    return next((row for row in rows if exclude is None or row.tid != exclude), None)


def add_own_nominee(db: Session, *, current_user: dict, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    family = owned_row(db, nc_FamilyDetails, payload["family_tid"], employee, "Family record")
    if _nominee_duplicate(db, employee.job_code, family.tid, payload["scheme"]):
        raise HTTPException(status_code=409, detail="This family member is already a nominee for the scheme")
    assert_nominee_share(_nominee_shares(db, employee.job_code, payload["scheme"]), payload["share_percent"])
    assert_guardian(family.dob, payload.get("guardian_name"))
    created = nc_Nominee(
        employee_code=employee.employee_code,
        job_code=employee.job_code,
        family_tid=family.tid,
        scheme=payload["scheme"],
        share_percent=payload["share_percent"],
        guardian_name=payload.get("guardian_name"),
        created_by=actor,
        deleted=False,
    )
    db.add(created)
    db.flush()
    record_change(db, "nominee", created.tid, ["created", "scheme", "share_percent"], actor)
    return nominee_data(created)


def update_own_nominee(db: Session, *, current_user: dict, tid: UUID, payload: dict) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_Nominee, tid, employee, "Nominee")
    family_tid = payload.get("family_tid", current.family_tid)
    family = owned_row(db, nc_FamilyDetails, family_tid, employee, "Family record")
    scheme = payload.get("scheme", current.scheme)
    share = payload.get("share_percent", current.share_percent)
    guardian = payload["guardian_name"] if "guardian_name" in payload else current.guardian_name
    if _nominee_duplicate(db, employee.job_code, family.tid, scheme, exclude=current.tid):
        raise HTTPException(status_code=409, detail="This family member is already a nominee for the scheme")
    assert_nominee_share(_nominee_shares(db, employee.job_code, scheme, exclude=current.tid), share)
    assert_guardian(family.dob, guardian)
    changed: list[str] = []
    for field, value in payload.items():
        track(current, field, value, changed)
    finalize_update(current, changed, actor, "nominee", current.tid, db)
    return nominee_data(current)


def delete_own_nominee(db: Session, *, current_user: dict, tid: UUID) -> dict:
    employee, actor = _own_employee(db, current_user)
    current = owned_row(db, nc_Nominee, tid, employee, "Nominee")
    changed: list[str] = []
    track(current, "deleted", True, changed)
    finalize_update(current, changed, actor, "nominee", current.tid, db)
    return {"tid": str(current.tid), "deleted": True}


def list_own_family(db: Session, *, current_user: dict) -> list[dict]:
    employee, _actor = _own_employee(db, current_user)
    rows = (
        db.query(nc_FamilyDetails)
        .filter(nc_FamilyDetails.job_code == employee.job_code, not_deleted(nc_FamilyDetails.deleted))
        .order_by(nc_FamilyDetails.crdate_time.asc())
        .all()
    )
    return [family_data(row) for row in rows]


def list_own_emergency_contacts(db: Session, *, current_user: dict) -> list[dict]:
    employee, _actor = _own_employee(db, current_user)
    return [emergency_data(row) for row in _emergency_rows(db, employee.job_code)]


def list_own_education(db: Session, *, current_user: dict) -> list[dict]:
    employee, _actor = _own_employee(db, current_user)
    rows = (
        db.query(nc_Education)
        .filter(nc_Education.job_code == employee.job_code, not_deleted(nc_Education.deleted))
        .order_by(nc_Education.start_year.desc(), nc_Education.crdate_time.desc())
        .all()
    )
    return [education_data(row) for row in rows]


def list_own_previous_employment(db: Session, *, current_user: dict) -> list[dict]:
    employee, _actor = _own_employee(db, current_user)
    rows = (
        db.query(nc_PreviousEmployment)
        .filter(
            nc_PreviousEmployment.job_code == employee.job_code,
            not_deleted(nc_PreviousEmployment.deleted),
        )
        .order_by(nc_PreviousEmployment.start_date.desc())
        .all()
    )
    return [experience_data(row) for row in rows]


def list_own_nominees(db: Session, *, current_user: dict) -> list[dict]:
    """Nominee rows for the signed-in employee. Call only when explicitly requested."""
    employee, _actor = _own_employee(db, current_user)
    rows = (
        db.query(nc_Nominee)
        .filter(nc_Nominee.job_code == employee.job_code, not_deleted(nc_Nominee.deleted))
        .order_by(nc_Nominee.crdate_time.asc())
        .all()
    )
    return [nominee_data(row) for row in rows]
