from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from sqlalchemy import literal
from sqlalchemy import cast, String, literal
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from models.job_posting import nc_job_posting
from models.user import nc_user
from schemas.job_posting import jobPosting, inactivatePosting, activatePosting
import uuid        
from sqlalchemy import func
import os
import shutil
from pathlib import Path

router = APIRouter()


UPLOAD_DIR = "uploads"



@router.get("/getJobPosting")
def getJobPosting(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:
        # getting the postings from DB

        jobs = db.query(nc_job_posting).all()
        return jobs

    except HTTPException:
        raise
    except Exception as e:

        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error getting job postings: {str(e)}"
        )





@router.post("/createJobposting")
async def create_job(
    postingName: str = Form(...),
    postingLocation: str = Form(...),
    expRequired: int = Form(...),
    lowestSalaryRange: int = Form(...),
    highestSalaryRange: int = Form(...),
    document: UploadFile = File(...),    
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        
        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_email"]).first()
        # checking if member has access to create job posting
        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to create a job posting."
            )

        # 1. Generate the Job ID (or get it from your DB insert)
        job_id = str(uuid.uuid4())

        # Get the user_id (UUID) from the database record
        user_id = user.user_id

        # Creating new job posting
        new_job = nc_job_posting(
            job_id = job_id,
            postingName = postingName,
            postingLocation = postingLocation,
            experienceRequired = expRequired,
            resource_type="JD",  
            LowestSalaryRange= lowestSalaryRange,
            HighestSalaryRange= highestSalaryRange,
            pdf_file_path = "./JD/"+job_id+".pdf",
            status=1,  
            created_by=user_id
        )
            
        if document:
            # 2. Rename the file using the job_id
            file_extension = document.filename.split(".")[-1]
            final_filename = f"{job_id}.{file_extension}"
            
            # 3. Save the file to your uploads folder
            save_path = f"./JD/{final_filename}"
            with open(save_path, "wb") as buffer:
                shutil.copyfileobj(document.file, buffer)

        # inserting into the database.
        db.add(new_job)
        db.commit()
        db.refresh(new_job)
        
        return {
            "status": "success",
            "message": "Job posting created successfully",
            "job_id": str(new_job.job_id),
            "created_at": new_job.created_at.isoformat() if new_job.created_at else None
        }
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error creating job posting: {str(e)}"
        )













@router.put("/inactivatePosting")
def inactivePosting(
    postingDetails: inactivatePosting,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        # checking if the posting exists?
        posting = db.query(nc_job_posting).filter(nc_job_posting.job_id == postingDetails.job_id).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Posting with job_id {postingDetails.job_id} not found"
            )
        
        # checking if the posting is already inactive?
        if posting.status == 0:
            return {
                "status": "failure",
                "message": "Posting already inactive",
                "job_id": str(postingDetails.job_id)
            }



        # checking if member can inactivate job posting?
        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_email"]).first()

        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to change status of any job posting."
            )



        qry = (update(nc_job_posting).where(nc_job_posting.job_id == postingDetails.job_id).values(status=0, updated_by = current_user["member_id"]))
        db.execute(qry)
        db.commit()


        return {
                "status": "success",
                "message": "Job posting now inactive",
                "job_id": str(postingDetails.job_id),
                "updated_by": current_user["member_id"]
            }
    
    except HTTPException:
        raise
    except Exception as e:
        # rollback to be done if there is any exception...
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error inactivating job posting: {str(e)}"
        )
    



@router.put("/activatePosting")
def activatePosting(
    postingDetails: activatePosting,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    try:
        
        # checking if the posting exists?
        posting = db.query(nc_job_posting).filter(nc_job_posting.job_id == postingDetails.job_id).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Posting with job_id {postingDetails.job_id} not found"
            )
        
        # checking if the posting is already active?
        if posting.status == 1:
            return {
                "status": "failure",
                "message": "Posting already active",
                "job_id": str(postingDetails.job_id)
            }
        

        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_email"]).first()

        # checking if member can inactivate job posting?
        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to change status of any job posting."
            )


        # executing querry
        qry = (update(nc_job_posting).where(nc_job_posting.job_id == postingDetails.job_id).values(status=1, updated_by = current_user["member_id"]))
        db.execute(qry)
        db.commit()


        return {
                "status": "success",
                "message": "Job posting now active",
                "job_id": str(postingDetails.job_id),
                "updated_by": current_user["member_id"]
            }
    
    except HTTPException:
        raise
    except Exception as e:
        # bd rollback to be done incase of any exception.
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error activating job posting: {str(e)}"
        )
    

