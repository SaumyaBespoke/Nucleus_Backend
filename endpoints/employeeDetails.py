from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

import security
from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from schemas.employeeDetails import (
    EmployeeCreate,
    EmployeeUpdate,
    EmployeeUpsertResponse,
    PhotoUploadResponse,
    ViewPersonalDetailsResponse,
)
from services.personal_info import (
    actor_id,
    build_full_name,
    finalize_update,
    iso,
    not_deleted,
    resolve_employee,
    track,
    work_email_for,
)
from services.uploads import PHOTO_MAX_BYTES, read_upload, remove_stored_file, resolve_stored_file, save_bytes

router = APIRouter()

PROFILE_FIELDS = {
    "firstName": "first_name",
    "middleName": "middle_name",
    "lastName": "last_name",
    "dob": "dob",
    "gender": "gender",
    "bloodGroup": "blood_group",
    "maritalStatus": "marital_status",
    "nationality": "nationality",
    "fatherName": "father_name",
    "motherName": "mother_name",
    "spouseName": "spouse_name",
    "marriageDate": "marriage_date",
    "isDisabled": "is_disabled",
    "disabilityDetail": "disability_detail",
    "consentGiven": "consent_given",
}


def _personal_data(employee: nc_EmployeeDetails, work_email: Optional[str]) -> dict:
    return {
        "job_code": str(employee.job_code),
        "employee_code": employee.employee_code,
        "first_name": employee.first_name,
        "middle_name": employee.middle_name,
        "last_name": employee.last_name,
        "full_name": employee.full_name,
        "dob": iso(employee.dob),
        "gender": employee.gender,
        "blood_group": employee.blood_group,
        "marital_status": employee.marital_status,
        "nationality": employee.nationality,
        "profile_photograph": employee.profile_photograph,
        "work_email": work_email,
        "father_name": employee.father_name,
        "mother_name": employee.mother_name,
        "spouse_name": employee.spouse_name,
        "marriage_date": iso(employee.marriage_date),
        "is_disabled": bool(employee.is_disabled),
        "disability_detail": employee.disability_detail,
        "consent_given": bool(employee.consent_given),
        "consent_at": iso(employee.consent_at),
        "created_at": iso(employee.crdate_time),
        "updated_at": iso(employee.update_time),
    }


def _apply_profile_rules(employee: nc_EmployeeDetails, provided: dict) -> dict:
    status = provided.get("maritalStatus", employee.marital_status)
    marriage = provided["marriageDate"] if "marriageDate" in provided else employee.marriage_date
    if status == "Married" and marriage is None:
        raise HTTPException(status_code=422, detail="marriageDate is required when marital status is Married")
    if "firstName" in provided and not provided["firstName"]:
        raise HTTPException(status_code=422, detail="firstName cannot be empty")
    if "lastName" in provided and not provided["lastName"]:
        raise HTTPException(status_code=422, detail="lastName cannot be empty")

    is_disabled = provided.get("isDisabled", employee.is_disabled)
    if not is_disabled:
        provided = dict(provided)
        provided["disabilityDetail"] = None
    return provided


@router.post("/addEmployeeDetails", response_model=EmployeeUpsertResponse)
def addEmployeeDetails(
    employeeDetails: EmployeeCreate,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        user_id = actor_id(current_user)
        existing = (
            db.query(nc_EmployeeDetails)
            .filter(nc_EmployeeDetails.user_id == user_id, not_deleted(nc_EmployeeDetails.deleted))
            .first()
        )
        if existing:
            raise HTTPException(status_code=409, detail="member details already exist")

        now = datetime.now(timezone.utc) if employeeDetails.consentGiven else None
        created = nc_EmployeeDetails(
            user_id=user_id,
            first_name=employeeDetails.firstName,
            middle_name=employeeDetails.middleName,
            last_name=employeeDetails.lastName,
            full_name=build_full_name(employeeDetails.firstName, employeeDetails.middleName, employeeDetails.lastName),
            dob=employeeDetails.dob,
            gender=employeeDetails.gender,
            blood_group=employeeDetails.bloodGroup,
            marital_status=employeeDetails.maritalStatus,
            nationality=employeeDetails.nationality,
            father_name=employeeDetails.fatherName,
            mother_name=employeeDetails.motherName,
            spouse_name=employeeDetails.spouseName,
            marriage_date=employeeDetails.marriageDate,
            is_disabled=employeeDetails.isDisabled,
            disability_detail=employeeDetails.disabilityDetail,
            consent_given=employeeDetails.consentGiven,
            consent_at=now,
            created_by=user_id,
            deleted=False,
        )
        db.add(created)
        db.commit()
        db.refresh(created)
        return {
            "status": "success",
            "message": "Member details added successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(created.job_code),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error adding employee profile: {exc}")


@router.get("/viewPersonalDetails", response_model=ViewPersonalDetailsResponse)
def viewPersonalDetails(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        return {
            "status": "success",
            "data": _personal_data(employee, work_email_for(db, employee)),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error retrieving employee profile: {exc}")


@router.put("/updatePersonalDetails", response_model=EmployeeUpsertResponse)
def updatePersonalDetails(
    employeeDetails: EmployeeUpdate,
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        provided = employeeDetails.model_dump(exclude_unset=True)
        from services.employee.self_service import (
            assert_employee_cannot_use_personal_update,
            assert_no_direct_name_update,
            assert_no_hr_approval_personal_fields,
        )

        # Employees must use contact/demographics/photo/section/name-change APIs.
        # Legal name goes through name-change requests. DOB and nationality are
        # never writable here for any role; a dedicated authorized HR workflow
        # is required and is not available in this release.
        if employee_code is None:
            assert_employee_cannot_use_personal_update(current_user, db)
        assert_no_direct_name_update(provided)
        assert_no_hr_approval_personal_fields(provided)
        provided = {
            key: value
            for key, value in provided.items()
            if key not in {"firstName", "middleName", "lastName", "dob", "nationality"}
        }
        if not provided:
            raise HTTPException(
                status_code=422,
                detail="No updatable personal fields were provided",
            )
        provided = _apply_profile_rules(employee, provided)
        changed = []
        for key, value in provided.items():
            track(employee, PROFILE_FIELDS[key], value, changed)
        if any(field in changed for field in ("first_name", "middle_name", "last_name")):
            track(
                employee,
                "full_name",
                build_full_name(employee.first_name, employee.middle_name, employee.last_name),
                changed,
            )
        if employee.consent_given and employee.consent_at is None:
            track(employee, "consent_at", datetime.now(timezone.utc), changed)
        if not employee.consent_given and employee.consent_at is not None:
            track(employee, "consent_at", None, changed)
        actor = actor_id(current_user)
        finalize_update(employee, changed, actor, "employee", employee.job_code, db)
        # Notify only when HR updates another employee's meaningful profile fields.
        if changed and employee.user_id is not None and str(employee.user_id) != str(actor):
            from services.notifications.employee_events import notify_profile_updated

            notify_profile_updated(db, employee=employee, changed_fields=changed)
        db.commit()
        return {
            "status": "success",
            "message": "Member details updated successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error updating employee profile: {exc}")


@router.delete("/personalDetails", response_model=EmployeeUpsertResponse)
def deletePersonalDetails(
    employee_code: int = Query(...),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        security.require_roles(current_user, db, (2, 3))
        employee = (
            db.query(nc_EmployeeDetails)
            .filter(
                nc_EmployeeDetails.employee_code == employee_code,
                not_deleted(nc_EmployeeDetails.deleted),
            )
            .first()
        )
        if employee is None:
            raise HTTPException(status_code=404, detail="Employee profile not found")
        changed = []
        track(employee, "deleted", True, changed)
        finalize_update(employee, changed, actor_id(current_user), "employee", employee.job_code, db)
        db.commit()
        return {
            "status": "success",
            "message": "Member details deleted successfully",
            "member_id": str(current_user["member_id"]),
            "job_code": str(employee.job_code),
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error deleting employee profile: {exc}")


@router.post("/uploadProfilePhoto", response_model=PhotoUploadResponse)
def uploadProfilePhoto(
    file: UploadFile = File(...),
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        data, kind, _content_type = read_upload(file, PHOTO_MAX_BYTES, {"jpg", "png", "webp"})
        previous = employee.profile_photograph
        relative = save_bytes(employee.employee_code, "photo", kind, data)
        changed = []
        track(employee, "profile_photograph", relative, changed)
        finalize_update(employee, changed, actor_id(current_user), "employee", employee.job_code, db)
        db.commit()
        remove_stored_file(employee.employee_code, previous)
        return {
            "status": "success",
            "message": "Profile photograph uploaded",
            "profile_photograph": relative,
        }
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error uploading profile photograph: {exc}")


@router.get("/profilePhoto")
def profilePhoto(
    employee_code: Optional[int] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    try:
        employee = resolve_employee(current_user, db, employee_code)
        if not employee.profile_photograph:
            raise HTTPException(status_code=404, detail="Profile photograph not found")
        path = resolve_stored_file(employee.employee_code, employee.profile_photograph)
        return FileResponse(path=str(path), filename=path.name)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error retrieving profile photograph: {exc}")
