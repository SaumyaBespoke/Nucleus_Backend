import logging
from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional, Union
import security
from database import get_db
from models.leaves import nc_leave_balance, nc_leave_request
from models.project import nc_project
from models.jobDetails import nc_job_role
from schemas.jobDetails import jobDetails, inactivateJobRole, activateJobRole, updateJobCode
from schemas.leaves import leaveDetails, updateLeaveDetails
from schemas.apiResponses import (
    MessageResponse,
    CreateLeavesResponse,
    ApplyLeavesResponse,
    LeavesCountResponse,
    UpdateLeavesResponse,
)
from models.user import nc_user
from models.employeeDetails import nc_EmployeeDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()
logger = logging.getLogger("nucleus.api")



# -------------- create leaves ----------------------
@router.post("/createLeaves", response_model=CreateLeavesResponse)
def createLeaves(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):  
    try:
        # recruiter/admin can add leaves details
        security.require_roles(current_user, db, (3,2))

        allMembers = db.query(nc_user).filter(nc_user.status == 1 ).all()

        for members in allMembers:
            members.user_id

            employee = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == members.user_id).first()
            if not employee:
                continue

            existing_leaves = db.query(nc_leave_balance).filter(nc_leave_balance.job_code == employee.job_code).first()
            if existing_leaves:
                continue

            get_casual = nc_leave_balance(
                job_code = members.user_id,
                leave_type = "Casual",
                leave_per_year = 7,
                carry_forward = 0,
                leave_used = 0,
                status = 1 #1 = Active, 2 = Inactive
            )
            get_sick = nc_leave_balance(
                job_code = members.user_id,
                leave_type = "Sick",
                leave_per_year = 7,
                carry_forward = 7,
                leave_used = 0,
                status = 1 #1 = Active, 2 = Inactive
            )
            get_earnedLeaves = nc_leave_balance(
                job_code = members.user_id,
                leave_type = "Earned Leave",
                leave_per_year = 15,
                carry_forward = 15,
                leave_used = 0,
                status = 1 #1 = Active, 2 = Inactive
            )

            db.add(get_casual)
            db.add(get_earnedLeaves)
            db.add(get_sick)

        db.commit()

        return {
            "status": "Success",
            "message": "All members have been asigned Leaves"
        }


    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error creating leaves: {str(e)}"
        )
    



    
# ----------------------- get leaves count --------------------------


@router.get("/getLeavesCount", response_model=Union[LeavesCountResponse, MessageResponse])
def getLeavesCount(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
): 
    try: 
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        # print(checkExistance)
        if not checkExistance:
            return {
                "message": "member does not exist"
            }
        leaves = (
            db.query(nc_leave_balance)
            .filter(nc_leave_balance.job_code == current_user["member_id"])
            .all()
        )
        if not leaves:
            return {
                "message": "No leaves exist for member."
            }

        serialized_leaves = [
            {
                "leave_balance_code": str(leave.leave_balance_code),
                "leave_type": leave.leave_type,
                "leave_per_year": leave.leave_per_year,
                "carry_forward": leave.carry_forward,
                "leave_used": leave.leave_used,
                "status": leave.status,
            }
            for leave in leaves
        ]

        return {
            "status": "success",
            "member_user_id": str(current_user["member_id"]),
            "leavesDetails": serialized_leaves
        }




    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error creating leaves: {str(e)}"
        )
    




# ----------------- Apply Leaves ---------------------
@router.post("/getApplyLeaves", response_model=ApplyLeavesResponse)
def postApplyLeaves(
    leaveDetails: leaveDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
): 
    try:
        # Active means deleted is false. A null deleted flag is not an active record.
        employees = (
            db.query(nc_EmployeeDetails)
            .filter(
                nc_EmployeeDetails.user_id == current_user["member_id"],
                nc_EmployeeDetails.deleted == False,
            )
            .limit(2)
            .all()
        )
        if not employees:
            raise HTTPException(
                status_code=404,
                detail="No active employee record exists for this user",
            )
        if len(employees) > 1:
            raise HTTPException(
                status_code=409,
                detail="Multiple active employee records exist for this user",
            )
        employee = employees[0]

        job_role = db.query(nc_job_role).filter(nc_job_role.job_code == employee.job_code).first()
        if not job_role:
            raise HTTPException(status_code=404, detail="No job role found for member")

        project = db.query(nc_project).filter(nc_project.project_code == job_role.project_code).first()
        if not project:
            raise HTTPException(status_code=404, detail="No project found for member")

        request_code = uuid.uuid4()
        apply_leave = nc_leave_request(
            leave_request_code=request_code,
            job_code=employee.job_code,
            leave_type=leaveDetails.leave_type,
            leave_count=leaveDetails.leave_count,
            approvedBy=project.project_lead,
            leave_comment=leaveDetails.leave_comment,
            status=1,  # 1 = Applied, 2 = Approved, 0 = Rejected
        )
        db.add(apply_leave)
        db.commit()

        return {
            "status": "Success",
            "message": "Leave application submitted",
            "leave_request_code": str(request_code),
        }

    except HTTPException:
        raise
    except Exception:
        db.rollback()
        logger.exception("Leave application failed")
        raise HTTPException(
            status_code=500,
            detail="Error applying for leave",
        )
    



#  ------------------ approve/reject leaves ---------------------------
@router.post("/updateLeaves", response_model=UpdateLeavesResponse)
def updateLeaves(
    updateLeaveDetails: updateLeaveDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
): 
    try: 
        security.require_roles(current_user, db, (1,2,3))

        if updateLeaveDetails.status == "Approve":
            leave_status = 2
        else: 
            leave_status = 0

        qry = (update(nc_leave_request).where(nc_leave_request.leave_request_code == updateLeaveDetails.leave_code).
               values(status=leave_status, updated_by = current_user["member_id"], update_datetime = datetime.now()))
        db.execute(qry)
        db.commit()

        return {
            "status": "Successful",
            "leave_code": updateLeaveDetails.leave_code,
            "updatedLeaveStatus": updateLeaveDetails.status
        }
    
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error updating leave status: {str(e)}"
        )