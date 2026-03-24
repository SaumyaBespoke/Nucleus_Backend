from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from models.job_posting import nc_job_posting
from models.employeeDetails import nc_EmployeeDetails
from schemas.employeeDetails import employeeDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()



# -------------- to add personal details of memebers ----------------------

@router.post("/addEmployeeDetails")
def addEmployeeDetails(
    employeeDetails: employeeDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # check if member details already exist or not.
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).all()
        if checkExistance:
            return {
                "message": "member details already exist"
            }
        else:
            job_code = str(uuid.uuid4())
            
            newEmpDetails = nc_EmployeeDetails(
                job_code =  job_code,
                user_id = current_user["member_id"],
                first_name = employeeDetails.firstName,
                middle_name = employeeDetails.middleName,
                last_name = employeeDetails.lastName,
                full_name = str(employeeDetails.firstName) +" "+ str(employeeDetails.middleName) +" "+ str(employeeDetails.lastName),
                dob = employeeDetails.dob,
                gender = employeeDetails.gender,
                blood_group = employeeDetails.bloodGroup,
                marital_status = employeeDetails.maritalStatus,
                nationality = employeeDetails.nationality,
                profile_photograph = employeeDetails.profilephotograph,
                created_by = current_user["member_id"],
                deleted = False
            )

            db.add(newEmpDetails)
            db.commit()
            # commit all changes and return
            return {
                "status": "success",
                "message": "Member details updated successfully",
                "member_id": current_user["member_id"],
                "job_code": job_code 
            }


    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding employee profile: {str(e)}"
        )





# -------------- to get personal details of memebers ----------------------

@router.get("/viewPersonalDetails")
def viewPersonalDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        # Convert member_id to UUID if it's a string
        user_id_uuid = uuid.UUID(current_user["member_id"]) if isinstance(current_user["member_id"], str) else current_user["member_id"]
        
        # Get the employee details for the current user
        employee_details = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == user_id_uuid,
            nc_EmployeeDetails.deleted == False
        ).first()
        
        # Check if employee details exist
        if not employee_details:
            raise HTTPException(
                status_code=404,
                detail="Employee details not found"
            )
        
        # Return the employee details in a structured format
        return {
            "status": "success",
            "data": {
                "job_code": str(employee_details.job_code),
                "employee_code": employee_details.employee_code,
                "first_name": employee_details.first_name,
                "middle_name": employee_details.middle_name,
                "last_name": employee_details.last_name,
                "full_name": employee_details.full_name,
                "dob": employee_details.dob.isoformat() if employee_details.dob else None,
                "gender": employee_details.gender,
                "blood_group": employee_details.blood_group,
                "marital_status": employee_details.marital_status,
                "nationality": employee_details.nationality,
                "profile_photograph": employee_details.profile_photograph,
                "created_at": employee_details.crdate_time.isoformat() if employee_details.crdate_time else None,
                "updated_at": employee_details.update_time.isoformat() if employee_details.update_time else None
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error retrieving employee profile: {str(e)}"
        )










# -------------- to update personal details of memebers ----------------------


@router.put("/updatePersonalDetails")
def updatePersonalDetails(
    employeeDetails: employeeDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # check if there is any details persent or not to update.
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"], nc_EmployeeDetails.deleted.is_(False)).all()
        if not checkExistance:
            return {
                "message": "member details doesnot exist"
            }
        else:
            # if details are present then update the details
            job_code = str(uuid.uuid4())
            
            newEmpDetails = nc_EmployeeDetails(
                job_code =  job_code,
                user_id = current_user["member_id"],
                first_name = employeeDetails.firstName,
                middle_name = employeeDetails.middleName,
                last_name = employeeDetails.lastName,
                full_name = str(employeeDetails.firstName) +" "+ str(employeeDetails.middleName) +" "+ str(employeeDetails.lastName),
                dob = employeeDetails.dob,
                gender = employeeDetails.gender,
                blood_group = employeeDetails.bloodGroup,
                marital_status = employeeDetails.maritalStatus,
                nationality = employeeDetails.nationality,
                profile_photograph = employeeDetails.profilephotograph,
                created_by = current_user["member_id"],
                deleted = False,

            )
            # update current entry and mark it as deleted.
            RowUpdate = (
                db.query(nc_EmployeeDetails)
                .filter(
                    nc_EmployeeDetails.deleted.is_(False),
                    nc_EmployeeDetails.user_id == current_user["member_id"]
                )
                .first()
                )

            if RowUpdate:
                RowUpdate.first_name = employeeDetails.firstName,
                RowUpdate.middle_name = employeeDetails.middleName,
                RowUpdate.last_name = employeeDetails.lastName,
                RowUpdate.full_name = str(employeeDetails.firstName) +" "+ str(employeeDetails.middleName) +" "+ str(employeeDetails.lastName),
                RowUpdate.dob = employeeDetails.dob,
                RowUpdate.gender = employeeDetails.gender,
                RowUpdate.blood_group = employeeDetails.bloodGroup,
                RowUpdate.marital_status = employeeDetails.maritalStatus,
                RowUpdate.nationality = employeeDetails.nationality,
                RowUpdate.updated_by = current_user["member_id"]
                RowUpdate.update_time = datetime.now()
                db.commit()
                db.refresh(RowUpdate)

            # make a new entry with the updated details.
            
            # commit and return
            return {
                "status": "success",
                "message": "Member details updated successfully",
                "member_id": current_user["member_id"],
                "job_code": job_code 
            }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding employee profile: {str(e)}"
        )







