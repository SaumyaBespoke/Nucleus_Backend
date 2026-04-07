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
from models.project import nc_project
from schemas.projects import addProject, updateProjectLead, updateProjectStatus, getProject
from models.user import nc_user
import uuid
import os
import shutil
from pathlib import Path

router = APIRouter()





# ------------------------  add project details -------------------------
@router.post("/addProjectDetails")
def addClientDetails(
    postProjectDetails: addProject,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # recruiter/admin can add compensation details
        security.require_roles(current_user, db, (2,3))

        if postProjectDetails.project_status == "Active":
            status = 1
        elif postProjectDetails.project_status == "Inactive":
            status = 2
        newProjectDetails = nc_project(
                project_Name = postProjectDetails.project_Name,
                project_status = status, #(active = 1, inactive = 2)
                project_lead = postProjectDetails.project_lead,
                created_by = current_user["member_id"]
            )

            

        db.add(newProjectDetails)
        db.commit()
        # commit and return
        return {
            "status": "success",
            "message": "Project details added successfully",
            "updated_by_member_id": current_user["member_id"],
        }

    # if you face any exception then return the exception error.
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error adding project details: {str(e)}"
        )
    



# ------------------------  update project status -------------------------

@router.post("/updateProjectStatus")
def updateProjectStatus(
    updateProjectStatus: updateProjectStatus,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
            security.require_roles(current_user, db, (2, 3))
            if updateProjectStatus.status == "inactive":
                status = 2
            elif updateProjectStatus.status == "active":
                status = 1

            qry = (update(nc_project).where(nc_project.project_code == updateProjectStatus.project_code).values(project_status = status))
            db.execute(qry)
            db.commit()


            return {
                "status": "success",
                "message": "project status updated successfully",
                "member_id": current_user["member_id"],
                "project_code": updateProjectStatus.project_code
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
    


# --------------------get project details ------------------------------


@router.get("/getProject")
def getProject(
    getProjectDetails: getProject,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        
        projectDetails = db.query(nc_project).filter(
            nc_project.project_code == getProjectDetails.project_code
        ).first()
        return {
            "status":"Success",
            "clientDetails": projectDetails
        }

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting project details: {str(e)}"
        )









# ------------------get all project details --------------------------

@router.get("/getAllProjectDetails")
def getAllProjectDetails(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        projectDetails = db.query(nc_project).all()
        return {
            "status":"Success",
            "clientDetails": projectDetails
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting project details: {str(e)}"
        )





