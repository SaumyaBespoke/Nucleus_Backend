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
from models.employeeDetails import nc_EmployeeDetails
from models.contactinfo import nc_ContactDetails
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()





# ------------------------  add contact info -------------------------

@router.post("/addcontactInfo")
def addcontactInfo(
    postcontactDetails: contactinfo,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_ContactDetails).filter(nc_ContactDetails.job_code == checkExistance.job_code).all()
        
        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        elif checkPresence:
            # check if the member details already exist
            return {
                "message": "contact details already exist",
                "member_id": current_user["member_id"],
                "job_code":  checkExistance.job_code
            }
        else:

            newEmpDetails = nc_ContactDetails(
                job_code =  checkExistance.job_code,
                employee_code = checkExistance.employee_code,
                personal_email = postcontactDetails.personal_email,
                mobile_number = postcontactDetails.mobile_number,
                alternate_contact_number = postcontactDetails.alternate_contact_number,
                current_address_line1 = postcontactDetails.current_address_line1,
                current_address_line2 = postcontactDetails.current_address_line2,
                current_city = postcontactDetails.current_city,
                current_state = postcontactDetails.current_state,
                current_country = postcontactDetails.current_country,
                current_postal_code = postcontactDetails.current_postal_code,
                permanent_address_line1 = postcontactDetails.permanent_address_line1,
                permanent_address_line2 = postcontactDetails.permanent_address_line2,
                permanent_city = postcontactDetails.permanent_city,
                permanent_state = postcontactDetails.permanent_state,
                permanent_country = postcontactDetails.permanent_country,
                permanent_postal_code = postcontactDetails.permanent_postal_code,
                emergency_contact_name = postcontactDetails.emergency_contact_name,
                emergency_contact_relationship = postcontactDetails.emergency_contact_relationship,
                emergency_contact_number = postcontactDetails.emergency_contact_number,
                preferred_communication_language = postcontactDetails.preferred_communication_language,
                created_by = current_user["member_id"],
                deleted = False
            )

            db.add(newEmpDetails)
            db.commit()
            # commit and return
            return {
                "status": "success",
                "message": "Member contact details updated successfully",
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








# ---------------------------- update Contact info --------------------------


@router.put("/updatecontactInfo")
def updatecontactInfo(
    postcontactDetails: contactinfo,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:

        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_ContactDetails).filter(nc_ContactDetails.deleted.is_(False), nc_ContactDetails.job_code == checkExistance.job_code).all()

        if not checkExistance:
            # check if the member is a valid user?
            return {
                "message": "member details does not exist"
            }
        elif not checkPresence:
            # if details are present then update the details
            return {
                "message": "contact details doesnot exist, Kindly add contact details."
            }
        else:
            # if details are present then update the current details and enter new details
            
            newContactDetails = nc_ContactDetails(
                job_code =  checkExistance.job_code,
                employee_code = checkExistance.employee_code,
                personal_email = postcontactDetails.personal_email,
                mobile_number = postcontactDetails.mobile_number,
                alternate_contact_number = postcontactDetails.alternate_contact_number,
                current_address_line1 = postcontactDetails.current_address_line1,
                current_address_line2 = postcontactDetails.current_address_line2,
                current_city = postcontactDetails.current_city,
                current_state = postcontactDetails.current_state,
                current_country = postcontactDetails.current_country,
                current_postal_code = postcontactDetails.current_postal_code,
                permanent_address_line1 = postcontactDetails.permanent_address_line1,
                permanent_address_line2 = postcontactDetails.permanent_address_line2,
                permanent_city = postcontactDetails.permanent_city,
                permanent_state = postcontactDetails.permanent_state,
                permanent_country = postcontactDetails.permanent_country,
                permanent_postal_code = postcontactDetails.permanent_postal_code,
                emergency_contact_name = postcontactDetails.emergency_contact_name,
                emergency_contact_relationship = postcontactDetails.emergency_contact_relationship,
                emergency_contact_number = postcontactDetails.emergency_contact_number,
                preferred_communication_language = postcontactDetails.preferred_communication_language,
                created_by = current_user["member_id"],
                deleted = False
            )



            # update current entry and mark it as deleted.
            RowUpdate = (
                db.query(nc_ContactDetails)
                .filter(
                    nc_ContactDetails.job_code == checkExistance.job_code, 
                    nc_ContactDetails.deleted.is_(False))
                    .first()
                    )
            
            if RowUpdate:
                RowUpdate.deleted = True
                RowUpdate.updated_by = current_user["member_id"]
                RowUpdate.update_time = datetime.now()
                db.commit()
                db.refresh(RowUpdate)



            db.add(newContactDetails)
            db.commit()
            # commit and return


            return {
                "status": "success",
                "message": "Member contact details updated successfully",
                "member_id": current_user["member_id"],
                "job_code": checkExistance.job_code 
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



@router.get("/getcontactInfo")
def getcontactInfo(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        checkExistance = db.query(nc_EmployeeDetails).filter(nc_EmployeeDetails.user_id == current_user["member_id"]).first()
        checkPresence = db.query(nc_ContactDetails).filter(nc_ContactDetails.deleted.is_(False), nc_ContactDetails.job_code == checkExistance.job_code).all()
        return {
            "status": "success",
            "message": "Contact information fetched successfully",
            "contactInfo": checkPresence
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching contact information: {str(e)}"
        )