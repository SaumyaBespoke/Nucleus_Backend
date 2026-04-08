from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional, Union
import security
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
from models.employeeDetails import nc_EmployeeDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()



# -------------- to add family details of memebers ----------------------
@router.post("/addJobDetails", response_model=Union[AddJobDetailsResponse, MessageResponse])
def addJobDetails(
    jobDetails: jobDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # check if member family details already exist or not.
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        # print(checkExistance)
        job_allocation = db.query(nc_job_role).filter(nc_job_role.job_code == jobDetails.job_code, nc_job_role.status == 1).first()
        if not checkExistance:
            return {
                "message": "member details does not exist"
            }
        elif job_allocation:
            return{
                "message": "member is already asigned a job role"
            }
        else:
            tid = str(uuid.uuid4())
            
            newJobRole = nc_job_role(
                job_code = jobDetails.job_code,
                job_role = jobDetails.job_role,
                job_responsiblities = jobDetails.job_responsiblities,
                tid = tid,
                project_code = jobDetails.project_code,
                client_code = jobDetails.client_code,
                status = 1,
                created_by = current_user["member_id"]        
            )


            db.add(newJobRole)
            db.commit()
            # commit all changes and return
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
        raise HTTPException(
            status_code=500,
            detail=f"Error job: {str(e)}"
        )





@router.put("/inactivateJobRole", response_model=JobRoleStatusResponse)
def inactivateJobRole(
    postingDetails: inactivateJobRole,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # checking if the posting exists?
        posting = db.query(nc_job_role).filter(nc_job_role.tid == postingDetails.tid).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Job role with tid {postingDetails.tid} not found"
            )
        
        # checking if the posting is already inactive?
        if posting.status == 0:
            return {
                "status": "failure",
                "message": "Job Role already inactive",
                "job_id": str(postingDetails.tid)
            }



        # recruiter/admin can update posting status
        security.require_roles(current_user, db, (2, 3))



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
        raise HTTPException(
            status_code=500,
            detail=f"Error inactivating job posting: {str(e)}"
        )
    



@router.put("/activateJobRole", response_model=JobRoleStatusResponse)
def activateJobRole(
    postingDetails: activateJobRole,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # checking if the posting exists?
        posting = db.query(nc_job_role).filter(nc_job_role.tid == postingDetails.tid).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Job role with tid {postingDetails.tid} not found"
            )
        
        # checking if the posting is already inactive?
        if posting.status == 1:
            return {
                "status": "failure",
                "message": "Job Role already active",
                "job_id": str(postingDetails.tid)
            }



        # recruiter/admin can update posting status
        security.require_roles(current_user, db, (2, 3))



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
        raise HTTPException(
            status_code=500,
            detail=f"Error activating job posting: {str(e)}"
        )
    



    




@router.put("/updateJobCode", response_model=Union[UpdateJobCodeResponse, JobRoleStatusResponse])
def updateJobCode(
    postingDetails: updateJobCode,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # checking if the posting exists?
        posting = db.query(nc_job_role).filter(nc_job_role.tid == postingDetails.tid).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Job role with tid {postingDetails.tid} not found"
            )
        
        # checking if the posting is already inactive?
        if posting.status == 1:
            return {
                "status": "failure",
                "message": "Job code already assigned to a job role",
                "job_id": str(postingDetails.tid)
            }



        # recruiter/admin can update posting status
        security.require_roles(current_user, db, (2, 3))



        qry = (update(nc_job_role).where(nc_job_role.tid == postingDetails.tid).values(job_code = postingDetails.job_code, updated_by = current_user["member_id"]))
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
        raise HTTPException(
            status_code=500,
            detail=f"Error activating job posting: {str(e)}"
        )
    


    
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
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching job details: {str(e)}"
        )