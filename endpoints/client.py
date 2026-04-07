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
from models.client import nc_client
from schemas.client import addClient, updateClient, getClient
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()





# ------------------------  add client details -------------------------
@router.post("/addClientDetails")
def addClientDetails(
    postClientDetails: addClient,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # recruiter/admin can add compensation details
        security.require_roles(current_user, db, (2,3))


        clientDetails = nc_client(
                client_Name = postClientDetails.client_Name,
                client_mail = postClientDetails.client_mail,
                client_phone = postClientDetails.client_phone,
                client_address = postClientDetails.client_address,
                client_country = postClientDetails.client_country,
                client_industry = postClientDetails.client_industry,
                client_status = 1, #(active = 1, inactive = 2)
                account_manager = postClientDetails.account_manager,
                created_by = current_user["member_id"]
            )

            

        db.add(clientDetails)
        db.commit()
        # commit and return
        return {
            "status": "success",
            "message": "Client details added successfully",
            "updated_by_member_id": current_user["member_id"],
        }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding client details: {str(e)}"
        )
    



# ------------------------  update client status -------------------------

@router.post("/updateClientStatus")
def updateClientStatus(
    postClientDetails: updateClient,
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
        checkPresence = db.query(nc_client).filter(nc_client.client_code == postClientDetails.client_code).all()
        if not checkPresence:
            # check if the member details already exist
            return {
                "message": "Client details doesnot exist",
                "member_id": current_user["member_id"],
                "client_code":  postClientDetails.client_code
            }
        else:
            if postClientDetails.status == "inactive":
                status = 2
            elif postClientDetails.status == "active":
                status = 1

            qry = (update(nc_client).where(nc_client.client_code == postClientDetails.client_code).values(client_status = status ))
            db.execute(qry)
            db.commit()


            return {
                "status": "success",
                "message": "Client status updated successfully",
                "member_id": current_user["member_id"],
                "client_code":  postClientDetails.client_code
            }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error uupdating client status: {str(e)}"
        )
    


# --------------------get client details ------------------------------


@router.get("/getClient")
def getClient(
    getClientDetails: getClient,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        
        clientDetails = db.query(nc_client).filter(
            nc_client.client_code == getClientDetails.client_code
        ).first()
        return {
            "status":"Success",
            "clientDetails": clientDetails
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting client details: {str(e)}"
        )









# ------------------get all client details --------------------------

@router.get("/getAllClientDetails")
def getAllClientDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        clientDetails = db.query(nc_client).all()
        return {
            "status":"Success",
            "clientDetails": clientDetails
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting client details: {str(e)}"
        )





