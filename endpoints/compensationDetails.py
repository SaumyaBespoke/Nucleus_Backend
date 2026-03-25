from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from schemas.contactinfo import contactinfo
from schemas.compensationDetails import compensationDetails
from models.employeeDetails import nc_EmployeeDetails
from models.bankDetails import nc_BankDetails
from models.user import nc_user
from models.compensationDetails import nc_CompensationDetails
from schemas.compensationDetails import addCompensationDetails, updateCompensationDetails, getMemberCompensationDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()





# ------------------------  add compensation details -------------------------

@router.post("/addCompensationDetails")
def addCompensationDetails(
    postCompensationDetails: addCompensationDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_email"]).first()

        # checking if member can iadd compensation details of the member?
        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to change compensation details of any member."
            )

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_CompensationDetails).filter(nc_CompensationDetails.job_code == postCompensationDetails.employee_code).all()
        
        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        elif checkPresence:
            # check if the member details already exist
            return {
                "message": "compensation details already exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        else:

            compensationDetails = nc_CompensationDetails(
                employee_code = postCompensationDetails.employee_code,
                job_code = checkPresence.job_code,
                basic_salary = postCompensationDetails.basic_salary,
                hra = postCompensationDetails.hra,
                special_allowance = postCompensationDetails.special_allowance,
                bonus = postCompensationDetails.bonus,
                pf = postCompensationDetails.pf,
                professional_tax = postCompensationDetails.professional_tax,
                tds = postCompensationDetails.tds,
                net_pay = postCompensationDetails.net_pay,
                created_by = current_user["member_id"]
            )

            

            db.add(compensationDetails)
            db.commit()
            # commit and return
            return {
                "status": "success",
                "message": "Member compensation details added successfully",
                "updated_by_member_id": current_user["member_id"],
                "updated_details_for_job_code":  checkExistance.job_code
            }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding compensation details: {str(e)}"
        )
    



# ------------------------  update compensation details -------------------------

@router.post("/updateCompensationDetails")
def updateCompensationDetails(
    postCompensationDetails: updateCompensationDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_CompensationDetails).filter(nc_CompensationDetails.job_code == postCompensationDetails.job_code).all()
        
        if checkExistance.accessLevel !=2 :
            # check if the member is a valid user?
            return {
                "message": "you don't have access to update compensation details."
            }
        elif not checkPresence:
            # check if the member details already exist
            return {
                "message": "member compensation details doesnot exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        else:

            qry = (update(nc_CompensationDetails).where(nc_CompensationDetails.job_id == postCompensationDetails.job_id).values(
                bankName = postCompensationDetails.bankName,
                accountNumber = postCompensationDetails.accountNumber,
                uan_number = postCompensationDetails.uan_number,
                pan_number = postCompensationDetails.pan_number,
                update_time = datetime.now(),
                updated_by = current_user["member_id"]))
            db.execute(qry)
            db.commit()


            return {
                "status": "success",
                "message": "Member Compensation details updated successfully",
                "member_id": current_user["member_id"],
                "job_code":  postCompensationDetails.job_code
            }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error uupdating compensation details: {str(e)}"
        )
    


# --------------------get compensation details ------------------------------


@router.get("/getCompensationDetails")
def getCompensationDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        # getting the bank details from DB

        compensationDetails = db.query(nc_CompensationDetails).filter(nc_CompensationDetails.job_code == current_user.job_code).all()
        return {
            "status":"Success",
            "compensationDetails": compensationDetails
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting compensation details: {str(e)}"
        )





# --------------------get compensation details ------------------------------


@router.get("/getMemberCompensationDetails")
def getMemberCompensationDetails(
    memberDetails: getMemberCompensationDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        # getting the bank details from DB

        compensationDetails = db.query(nc_CompensationDetails).filter(user_id = memberDetails.job_code).all()
        return {
            "status":"Success",
            "compensationDetails": compensationDetails
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting compensation details: {str(e)}"
        )



