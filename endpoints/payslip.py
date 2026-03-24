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
from models.compensationDetails import nc_CompensationDetails
from schemas.compensationDetails import addCompensationDetails, updateCompensationDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()


# # --------------------get paydetails details ------------------------------

@router.get("/getAllPayslips")
def getAllPayslips(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        
        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        
        result = (
            db.query(nc_EmployeeDetails, nc_CompensationDetails,nc_BankDetails)
            .join(nc_EmployeeDetails, nc_CompensationDetails.employee_code == nc_EmployeeDetails.employee_code)
            .join(nc_BankDetails, nc_BankDetails.employee_code == nc_EmployeeDetails.employee_code)
            .filter(nc_EmployeeDetails.deleted.is_(False))
            .all()
        )
        
        
        response = []
        for employeeDetails, comp,bank in result:
            response.append({
                "employeeDetails": employeeDetails.__dict__,
                "compensation": comp.__dict__,
                "bank":bank.__dict__
            })
            
            
            return {
            "status": "success",
            "message": "compensation details are as follows",
            "response": response
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting compensation details: {str(e)}"
        )
