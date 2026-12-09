from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional, Union
import security
from error_handling import internal_error
from database import get_db
from models.jobDetails import nc_job_role
from schemas.jobDetails import jobDetails, inactivateJobRole, activateJobRole, updateJobCode
from schemas.apiResponses import (
    MessageResponse,
    AddJobDetailsResponse,
    JobRoleStatusResponse,
    UpdateJobCodeResponse,
    GetJobDetailsResponse,
)
from models.client import nc_client
from models.employeeDetails import nc_EmployeeDetails
from models.project import nc_project
from services.personal_info import not_deleted
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()

# Who may create or change job assignments. These are the roles this module already
# allowed for activate/inactivate/updateJobCode; whether HR Admin (5) should replace
# Recruiter (2) here is part of the separate C-01 role decision.
JOB_ROLE_EDITORS = (security.RECRUITER, security.ORGANIZATION_ADMIN)


def _require_job_role_editor(current_user: dict, db: Session):
    """Role check first, before any lookup, so callers learn nothing about records."""
    return security.require_roles(current_user, db, JOB_ROLE_EDITORS)


def _uuid_or_422(value, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail=f"{label} is not a valid id")


def _active_employee(db: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    """The existing, not-deleted employee a job assignment belongs to (never trusted blindly)."""
    employee = (
        db.query(nc_EmployeeDetails)
        .filter(nc_EmployeeDetails.job_code == job_code, not_deleted(nc_EmployeeDetails.deleted))
        .first()
    )
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee not found")
    return employee


def _job_role_or_404(db: Session, tid) -> nc_job_role:
    posting = db.query(nc_job_role).filter(nc_job_role.tid == tid).first()
    if not posting:
        raise HTTPException(status_code=404, detail=f"Job role with tid {tid} not found")
    return posting




# -------------- assign a job role to an employee ----------------------
@router.post("/addJobDetails", response_model=Union[AddJobDetailsResponse, MessageResponse])
def addJobDetails(
    jobDetails: jobDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    """Recruiter / Super Admin: give an existing employee a job role.

    The employee is resolved from ``job_code`` and must exist and not be deleted;
    the project and client, when given, must exist.
    """
    try:
        _require_job_role_editor(current_user, db)
        job_code = _uuid_or_422(jobDetails.job_code, "job_code")
        _active_employee(db, job_code)
        project_code = _uuid_or_422(jobDetails.project_code, "project_code") if jobDetails.project_code else None
        if project_code and db.get(nc_project, project_code) is None:
            raise HTTPException(status_code=422, detail="Project not found")
        client_code = jobDetails.client_code
        if client_code and db.get(nc_client, client_code) is None:
            raise HTTPException(status_code=422, detail="Client not found")

        job_allocation = db.query(nc_job_role).filter(nc_job_role.job_code == job_code, nc_job_role.status == 1).first()
        if job_allocation:
            return{
                "message": "member is already asigned a job role"
            }

        tid = str(uuid.uuid4())
        newJobRole = nc_job_role(
            job_code = job_code,
            job_role = jobDetails.job_role,
            job_responsiblities = jobDetails.job_responsiblities,
            tid = tid,
            project_code = project_code,
            client_code = client_code,
            status = 1,
            created_by = current_user["member_id"]
        )
        db.add(newJobRole)
        db.commit()
        return {
            "status": "success",
            "message": "Member job details updated successfully",
            "member_id": current_user["member_id"],
            "job_TID": tid
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise internal_error("Error adding job details", e) from e





@router.put("/inactivateJobRole", response_model=JobRoleStatusResponse)
def inactivateJobRole(
    postingDetails: inactivateJobRole,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        # Role check before the lookup, so a non-editor learns nothing about job roles.
        _require_job_role_editor(current_user, db)
        posting = _job_role_or_404(db, postingDetails.tid)

        if posting.status == 0:
            return {
                "status": "failure",
                "message": "Job Role already inactive",
                "job_id": str(postingDetails.tid)
            }

        qry = (update(nc_job_role).where(nc_job_role.tid == postingDetails.tid).values(status=0, updated_by = current_user["member_id"]))
        db.execute(qry)
        db.commit()

        return {
                "status": "success",
                "message": "Job role now inactive",
                "job_id": str(postingDetails.tid),
                "updated_by": current_user["member_id"]
            }

    except HTTPException:
        raise
    except Exception as e:
        # rollback to be done if there is any exception...
        db.rollback()
        raise internal_error("Error inactivating job role", e) from e




@router.put("/activateJobRole", response_model=JobRoleStatusResponse)
def activateJobRole(
    postingDetails: activateJobRole,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        # Role check before the lookup, so a non-editor learns nothing about job roles.
        _require_job_role_editor(current_user, db)
        posting = _job_role_or_404(db, postingDetails.tid)

        if posting.status == 1:
            return {
                "status": "failure",
                "message": "Job Role already active",
                "job_id": str(postingDetails.tid)
            }

        qry = (update(nc_job_role).where(nc_job_role.tid == postingDetails.tid).values(status=1, updated_by = current_user["member_id"]))
        db.execute(qry)
        db.commit()

        return {
                "status": "success",
                "message": "Job role now active",
                "job_id": str(postingDetails.tid),
                "updated_by": current_user["member_id"]
            }

    except HTTPException:
        raise
    except Exception as e:
        # rollback to be done if there is any exception...
        db.rollback()
        raise internal_error("Error activating job role", e) from e




@router.put("/updateJobCode", response_model=Union[UpdateJobCodeResponse, JobRoleStatusResponse])
def updateJobCode(
    postingDetails: updateJobCode,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    """Move an inactive job role to another existing employee.

    An active role cannot be moved (it is assigned); inactivate it first. This is the
    existing rule and is intentional, not inverted.
    """
    try:
        # Role check before the lookup, so a non-editor learns nothing about job roles.
        _require_job_role_editor(current_user, db)
        new_job_code = _uuid_or_422(postingDetails.job_code, "job_code")
        posting = _job_role_or_404(db, postingDetails.tid)

        if posting.status == 1:
            return {
                "status": "failure",
                "message": "Job code already assigned to a job role",
                "job_id": str(postingDetails.tid)
            }

        _active_employee(db, new_job_code)

        qry = (update(nc_job_role).where(nc_job_role.tid == postingDetails.tid).values(job_code = new_job_code, updated_by = current_user["member_id"]))
        db.execute(qry)
        db.commit()

        return {
                "status": "success",
                "message": "Job code updated",
                "job_id": str(postingDetails.tid),
                "updated_by": current_user["member_id"]
            }

    except HTTPException:
        raise
    except Exception as e:
        # rollback to be done if there is any exception...
        db.rollback()
        raise internal_error("Error updating job code", e) from e



    
@router.get("/getJobDetails", response_model=Union[GetJobDetailsResponse, MessageResponse])
def getJobDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        if not checkExistance:
            return {
                "status": "success",
                "message": "Employee profile not found",
                "jobDetails": None,
            }
        jobDetailsData = db.query(nc_job_role).filter(nc_job_role.job_code == checkExistance.job_code).first()
        return {
            "status": "success",
            "message": "Job details fetched successfully",
            "jobDetails": jsonable_encoder(jobDetailsData) if jobDetailsData else None,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise internal_error("Error fetching job details", e) from e