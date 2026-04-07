from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from models.leaves import nc_leave_balance, nc_leave_request
from models.project import nc_project
from models.jobDetails import nc_job_role
from schemas.jobDetails import jobDetails, inactivateJobRole, activateJobRole, updateJobCode
from schemas.leaves import leaveDetails, updateLeaveDetails
from models.user import nc_user
from models.employeeDetails import nc_EmployeeDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()



# -------------- create leaves ----------------------
@router.post("/createLeaves")
def createLeaves(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):  
    try:
        # recruiter/admin can add compensation details
        security.require_roles(current_user, db, (3))

        allMembers = db.query(nc_user).filter(nc_user.status == 1 ).all()

        for members in allMembers:
            members.user_id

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
                leave_type = "sick",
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

            nc_leave_balance.add(get_casual)
            nc_leave_balance.add(get_earnedLeaves)
            nc_leave_balance.add(get_sick)

        nc_leave_balance.commit()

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


@router.get("/getLeavesCount")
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
        else:
        
            leaves = db.query(nc_leave_balance).filter(nc_leave_balance.job_code == current_user["member_id"])
            if not leaves:
                return {
                "message": "No leaves exist for member."
            }
            else:
                return {
                "status": "success",
                "member_user_id": current_user["member_id"],
                "leavesDetails": leaves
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
@router.post("/getApplyLeaves")
def postApplyLeaves(
    leaveDetails: leaveDetails,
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
        else:
            getProject = db.query(nc_job_role.project_code).filter(nc_job_role.job_code == current_user["member_id"]).first()
            getManager = db.query(nc_project.project_lead).filter(nc_project.project_code == getProject).first()
            applyLeaves = nc_leave_request(
                job_code = current_user["member_id"],
                leave_type = leaveDetails.leave_type,
                leave_count = leaveDetails.leave_count,
                approvedBy = getManager,
                leave_comment = leaveDetails.leave_comment,
                status = 1 #1 = Applied, 2 = Approved, 0 = Rejected
            )
            nc_leave_request.add(applyLeaves)
            nc_leave_request.commit()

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
            detail=f"Error applying for leaves: {str(e)}"
        )
    



#  ------------------ approve/reject leaves ---------------------------
@router.pust("/updateLeaves")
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