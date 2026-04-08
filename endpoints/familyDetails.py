from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from models.familyDetails import nc_FamilyDetails
from schemas.familyDetails import familyDetails, updateFamilyDetails
from models.employeeDetails import nc_EmployeeDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()



# -------------- to add family details of memebers ----------------------

@router.post("/addFamilyDetails")
def addFamilyDetails(
    FamilyDetails: familyDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # check if member family details already exist or not.
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        if not checkExistance:
            return {
                "message": "member details does not exist"
            }
        else:
            tid = str(uuid.uuid4())
            
            newFamilyDetails = nc_FamilyDetails(
                tid =  tid,
                employee_code = checkExistance.employee_code,
                job_code = checkExistance.job_code ,
                full_name = FamilyDetails.full_name,
                relation_type = FamilyDetails.relation_type,
                dob = FamilyDetails.dob,
                gender = FamilyDetails.gender,
                dependent = FamilyDetails.dependent,
                created_by = current_user["member_id"],
                deleted = False
            )


            db.add(newFamilyDetails)
            db.commit()
            # commit all changes and return
            return {
                "status": "success",
                "message": "Member family details updated successfully",
                "member_id": current_user["member_id"],
                "familyDetails_ID": tid 
            }


    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding employee profile: {str(e)}"
        )





# -------------- to get family details of memebers ----------------------

@router.get("/getFamilyDetails")
def getFamilyDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        if not checkExistance:
            return {
                "status": "success",
                "message": "Employee profile not found",
                "familyDetails": [],
            }
        rows = (
            db.query(nc_FamilyDetails)
            .filter(
                nc_FamilyDetails.job_code == checkExistance.job_code,
                nc_FamilyDetails.deleted.is_(False),
            )
            .all()
        )
        return {
            "status": "success",
            "message": "Family details fetched successfully",
            "familyDetails": jsonable_encoder(rows),
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching family details: {str(e)}"
        )










# -------------- to update family details of memebers ----------------------


@router.put("/updateFamilyDetails")
def updateFamilyDetails(
    FamilyDetails: updateFamilyDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        employee = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == current_user["member_id"]
        ).first()
        if not employee:
            raise HTTPException(status_code=404, detail="Employee profile not found")

        try:
            tid_uuid = uuid.UUID(str(FamilyDetails.tid))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid tid")

        existing = (
            db.query(nc_FamilyDetails)
            .filter(
                nc_FamilyDetails.tid == tid_uuid,
                nc_FamilyDetails.deleted.is_(False),
            )
            .first()
        )
        if not existing:
            return {"message": "Family record not found"}

        if existing.job_code != employee.job_code:
            raise HTTPException(status_code=403, detail="Not allowed to update this record")

        existing.deleted = True
        existing.updated_by = current_user["member_id"]
        existing.update_time = datetime.now()

        new_tid = str(uuid.uuid4())
        new_row = nc_FamilyDetails(
            tid=new_tid,
            employee_code=employee.employee_code,
            job_code=employee.job_code,
            full_name=FamilyDetails.full_name,
            relation_type=FamilyDetails.relation_type,
            dob=FamilyDetails.dob,
            gender=FamilyDetails.gender,
            dependent=FamilyDetails.dependent,
            created_by=current_user["member_id"],
            deleted=False,
        )
        db.add(new_row)
        db.commit()

        return {
            "status": "success",
            "message": "Member details updated successfully",
            "member_id": str(current_user["member_id"]),
            "fd_id": new_tid,
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error updating family details: {str(e)}"
        )







