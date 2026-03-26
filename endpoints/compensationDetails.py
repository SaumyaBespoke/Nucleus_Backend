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
        # recruiter/admin can add compensation details
        security.require_roles(current_user, db, (2, 3))

        checkExistance = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == current_user["member_id"]
        ).first()
        
        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        member_details = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.employee_code == postCompensationDetails.employee_code).first()
        checkPresence = db.query(nc_CompensationDetails).filter(nc_CompensationDetails.employee_code == postCompensationDetails.employee_code).all()
        if checkPresence:
            # check if the member details already exist
            return {
                "message": "compensation details already exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        elif not member_details:
            return {
                "message": "member is not an employee and details does not exist"
            }    
        else:

            compensationDetails = nc_CompensationDetails(
                employee_code = postCompensationDetails.employee_code,
                job_code = member_details.job_code,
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
                "updated_details_for_job_code":  member_details.job_code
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
        security.require_roles(current_user, db, (2, 3))

        checkExistance = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == current_user["member_id"]
        ).first()
        
        if not checkExistance:
            return {
                "message": "member details does not exist"
            }
        checkPresence = db.query(nc_CompensationDetails).filter(nc_CompensationDetails.job_code == checkExistance.job_code).all()
        if not checkPresence:
            # check if the member details already exist
            return {
                "message": "member compensation details doesnot exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        else:

            qry = (update(nc_CompensationDetails).where(nc_CompensationDetails.job_code == postCompensationDetails.job_code).values(
                basic_salary = postCompensationDetails.basic_salary,
                hra = postCompensationDetails.hra,
                special_allowance = postCompensationDetails.special_allowance,
                bonus = postCompensationDetails.bonus,
                pf = postCompensationDetails.pf,
                professional_tax = postCompensationDetails.professional_tax,
                tds = postCompensationDetails.tds,
                net_pay = postCompensationDetails.net_pay,
                update_time = datetime.now(),
                updated_by = current_user["member_id"]))
            db.execute(qry)
            db.commit()


            return {
                "status": "success",
                "message": "Member Compensation details updated successfully",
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
            detail=f"Error uupdating compensation details: {str(e)}"
        )
    


# --------------------get compensation details ------------------------------


@router.get("/getCompensationDetails")
def getCompensationDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        employee = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == current_user["member_id"],
            nc_EmployeeDetails.deleted == False
        ).first()
        if not employee:
            return {"message": "member details does not exist"}

        compensationDetails = db.query(nc_CompensationDetails).filter(
            nc_CompensationDetails.job_code == employee.job_code
        ).all()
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


@router.get("/getMemberCompensationDetails")
def getMemberCompensationDetails(
    memberDetails: getMemberCompensationDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        security.require_roles(current_user, db, (2, 3))

        compensationDetails = db.query(nc_CompensationDetails).filter(
            nc_CompensationDetails.job_code == memberDetails.job_code
        ).all()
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

@router.get("/compensation")
def getCompensation(
    employee_id: Optional[str] = Query(None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    """
    Frontend-friendly compensation endpoint.
    Returns a normalized object for the authenticated user (or recruiter/admin for explicit employee_id).
    """
    try:
        requester = db.query(nc_user).filter(nc_user.user_id == current_user["member_id"]).first()
        if not requester:
            raise HTTPException(status_code=401, detail="Invalid user")

        target_member_id = current_user["member_id"]
        if employee_id:
            # Allow cross-user lookup only for recruiter/admin
            if requester.accessLevel not in (2, 3):
                raise HTTPException(status_code=403, detail="Access denied")
            target_member_id = employee_id

        employee = db.query(nc_EmployeeDetails).filter(
            nc_EmployeeDetails.user_id == target_member_id,
            nc_EmployeeDetails.deleted == False
        ).first()
        if not employee:
            raise HTTPException(status_code=404, detail="Employee details not found")

        comp = db.query(nc_CompensationDetails).filter(
            nc_CompensationDetails.job_code == employee.job_code
        ).order_by(nc_CompensationDetails.crdate_time.desc()).first()
        if not comp:
            raise HTTPException(status_code=404, detail="Compensation details not found")

        basic = comp.basic_salary or 0
        hra = comp.hra or 0
        special = comp.special_allowance or 0
        bonus = comp.bonus or 0
        gross = basic + hra + special + bonus
        net = comp.net_pay if comp.net_pay is not None else gross - (comp.pf or 0) - (comp.professional_tax or 0) - (comp.tds or 0)

        return {
            "employee_id": str(target_member_id),
            "employee_code": employee.employee_code,
            "basic": basic,
            "hra": hra,
            "special_allowance": special,
            "bonus": bonus,
            "pf_employer": comp.pf or 0,
            "professional_tax": comp.professional_tax or 0,
            "tds": comp.tds or 0,
            "gross": gross,
            "net": net,
            "generated_at": comp.crdate_time.isoformat() if comp.crdate_time else None
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting compensation details: {str(e)}"
        )
