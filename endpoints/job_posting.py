from fastapi import APIRouter, Depends, HTTPException, status, Query, File, UploadFile, Form
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import update
from fastapi.encoders import jsonable_encoder
from typing import Optional
import security
from database import get_db
from models.job_posting import nc_job_posting
from models.user import nc_user
from schemas.job_posting import jobPosting, inactivatePosting, activatePosting
import uuid
import os
from pathlib import Path

router = APIRouter()



@router.get("/getJobPosting")
def getJobPosting(
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
  
    try:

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


@router.post("/jobPosting")
def postNewJob(
    postingDetails: jobPosting,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    
    """
    Create a new job posting.
    Requires authentication via JWT token.
    """
    try:
        
        
        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_id"]).first()

        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to create a new job posting."
            )




        # Get the user_id (UUID) from the database record
        user_id = user.user_id

        # Creating new job posting
        new_job = nc_job_posting(
            postingName = postingDetails.postingName,
            postingLocation = postingDetails.postingLocation,
            experienceRequired = postingDetails.expRequired,
            resource_type="JD",  
            LowestSalaryRange=postingDetails.lowestSalaryRange,
            HighestSalaryRange=postingDetails.highestSalaryRange,
            status=1,  
            created_by=user_id
        )
        
        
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
        
        posting = db.query(nc_job_posting).filter(nc_job_posting.job_id == postingDetails.job_id).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Posting with job_id {postingDetails.job_id} not found"
            )
        

        if posting.status == 0:
            return {
                "status": "failure",
                "message": "Posting already inactive",
                "job_id": str(postingDetails.job_id)
            }



        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_id"]).first()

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
        
        posting = db.query(nc_job_posting).filter(nc_job_posting.job_id == postingDetails.job_id).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"Posting with job_id {postingDetails.job_id} not found"
            )
        
        if posting.accessLevel != 2:
            return {
                "status": "failure",
                "message": "Only recruiters can update Posting status",
                "job_id": str(postingDetails.job_id)
            }
        

        if posting.status == 1:
            return {
                "status": "failure",
                "message": "Posting already active",
                "job_id": str(postingDetails.job_id)
            }
        

        user = db.query(nc_user).filter(nc_user.emailID == current_user["member_id"]).first()

        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to change status of any job posting."
            )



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
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error activating job posting: {str(e)}"
        )