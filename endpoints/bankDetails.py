from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from datetime import datetime
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from models.employeeDetails import nc_EmployeeDetails
from models.bankDetails import nc_BankDetails
from schemas.bankDetails import postBankDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()





# ------------------------  add bank details -------------------------

@router.post("/addBankDetails")
def addBankDetails(
    postBankDetails: postBankDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_BankDetails).filter(nc_BankDetails.job_code == checkExistance.job_code).all()
        
        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        elif checkPresence:
            # check if the member details already exist
            return {
                "message": "bank details already exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        else:

            bankDetails = nc_BankDetails(
                job_code = checkExistance.job_code,
                employee_code = checkExistance.employee_code,
                
                bankName = postBankDetails.bankName,
                accountNumber = postBankDetails.accountNumber,
                uan_number = postBankDetails.uan_number,
                pan_number = postBankDetails.pan_number,

                # uuid of user who created the entry in the table.
                created_by = current_user["member_id"]
            )

            

            db.add(bankDetails)
            db.commit()
            # commit and return
            return {
                "status": "success",
                "message": "Member bank details updated successfully",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding contact Information: {str(e)}"
        )
    



# ------------------------  update bank details -------------------------

@router.post("/updateBankDetails")
def updateBankDetails(
    postBankDetails: postBankDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_BankDetails).filter(nc_BankDetails.job_code == nc_BankDetails.job_code).all()
        
        if checkExistance.accessLevel !=2 :
            # check if the member is a valid user?
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to update bank details of other members."
            )
            
        elif not checkPresence:
            # check if the member details already exist
            return {
                "message": "member compensation details doesnot exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        else:

            qry = (update(nc_BankDetails).where(nc_BankDetails.job_id == postBankDetails.job_id).values(
                bankName = postBankDetails.bankName,
                accountNumber = postBankDetails.accountNumber,
                uan_number = postBankDetails.uan_number,
                pan_number = postBankDetails.pan_number,
                update_time = datetime.now(),
                updated_by = current_user["member_id"]))
            db.execute(qry)
            db.commit()


            db.commit()
            # commit and return
            return {
                "status": "success",
                "message": "Member bank details updated successfully",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding contact Information: {str(e)}"
        )
    


# --------------------get bank details ------------------------------


@router.get("/getBankDetails")
def getBankDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        # getting the bank details from DB

        bankDetails = db.query(nc_BankDetails).filter(user_id = current_user.current_user["member_id"]).all()
        return {
                "status": "success",
                "bankDetails":bankDetails
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting job postings: {str(e)}"
        )



# --------------------get all bank details ------------------------------

@router.get("/getAllBankDetails")
def getAllBankDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        
        if checkExistance.accessLevel !=2:
            # check if the member is a valid user?
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to view bank details of other members."
            )
        
        result = (
            db.query(nc_BankDetails)
            .join(nc_EmployeeDetails, nc_BankDetails.employee_code == nc_EmployeeDetails.employee_code)
            .filter(nc_EmployeeDetails.deleted == False)
            .all()
        )
        
        
        
        
        return {
            "status": "success",
            "message": "bank details are as follows",
            "bankDetails": result
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting bank details: {str(e)}"
        )
