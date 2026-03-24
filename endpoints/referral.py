from fastapi import APIRouter, Depends, HTTPException, status, Query, Form, File,UploadFile
from sqlalchemy.orm import Session
from models.referral import nc_referral
from models.user import nc_user
from models.job_posting import nc_job_posting
from pydantic import BaseModel, EmailStr, UUID4
from typing import Optional
from sqlalchemy import update
import uuid
from database import get_db
import shutil
from schemas.referral import jobDetails, job_id
import security
from PyPDF2 import PdfReader



router = APIRouter()

@router.post("/referral", )
def get_referred(
    job_id: UUID4 = Form(...),
    name: str = Form(...),
    emailID: EmailStr = Form(...),
    domain: str = Form(...),
    techStack: str = Form(...),
    experience: int = Form(...),
    familiarity: str = Form(...),
    duration: int = Form(...),
    comments: Optional[str] = Form(""),
    document: Optional[UploadFile] = File(None),  
    current_user:  dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
    ):


    try:
        ref_id = str(uuid.uuid4())

        newRefer = nc_referral(
            job_id = job_id,
            ref_id = ref_id,
            name = name,
            emailID = emailID,
            domain = domain,
            techStack = techStack,
            experience = experience,
            familiarity = familiarity,
            duration = duration,
            comments = comments,
            referred_by = current_user["member_id"],
            referred_byEmail = current_user["member_email"]
        )

        if document:
            # 2. Rename the file using the job_id
            file_extension = document.filename.split(".")[-1]
            final_filename = f"{ref_id}.{file_extension}"
            
            # 3. Save the file to your uploads folder
            save_path = f"./resumes/{final_filename}"
            with open(save_path, "wb") as buffer:
                shutil.copyfileobj(document.file, buffer)


        db.add(newRefer)
        db.commit()



        return {
            "status": "success",
            "message": "member referred successfully",
            "referenceID": ref_id,
            "referred_by": current_user["member_id"],
            "referred_byEmail": current_user["member_email"]
                }
    
    except HTTPException:
        raise
    except Exception as e:
        # rollback to be done if there is any exception...
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Error referring member: {str(e)}"
        )
    




@router.post("/getReferredMembers")
def getReferred(
    job_id: UUID4 = Form(...),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        user = db.query(nc_user).filter(nc_user.user_id == current_user["member_id"]).first()
        # checking if member can inactivate job posting?
        if user.accessLevel !=2 :
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to view referred members."
            )

        posting = db.query(nc_job_posting).filter(nc_job_posting.job_id == job_id).first()
        if not posting:
            raise HTTPException(
                status_code=404,
                detail=f"No job exists with job_id {job_id}"
            )


        # checking if there is any referrals?
        referrals = db.query(nc_referral).filter(nc_referral.job_id == job_id).all()
        if not referrals:
            raise HTTPException(
                status_code=404,
                detail=f"No members referred for job_id {job_id}."
            )
        

        return {
                "status": "success",
                "referenceDetails": referrals
                    }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error referring member: {str(e)}"
        )







@router.put("/updateReferralStatus")
def updateReferralStatus(
    referralDetails: jobDetails,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        user = db.query(nc_user).filter(nc_user.user_id == current_user["member_id"]).first()
        # checking if member can change status of application?
        if user.accessLevel !=2:
            raise HTTPException(
                status_code=403,
                detail=f"You don't have access to change member status."
            )



        # checking if there is any referrals?
        referrals = db.query(nc_referral).filter(nc_referral.ref_id == str(referralDetails.ref_id)).all()
        if not referrals:
            raise HTTPException(
                status_code=404,
                detail=f"No members referred for job_id {referralDetails.job_id}."
            )
        
        # if status == 0 : "Applied"
        # status == 1 : "Shortlisted"
        # status == 5 : "Hired"
        # status == -1 : Rejected
        if referralDetails.status == "Hired":   
            status = 5
        elif referralDetails.status == "Rejected":
            status = -1
        elif referralDetails.status == "Shortlisted":
            status = 1
        else:
            raise HTTPException(
                status_code=404,
                detail=f"Kindly enter correct status {referralDetails.ref_id}."
            )
            

        
        qry = (update(nc_referral).where(nc_referral.ref_id == referralDetails.ref_id).values(currentStatus=status))
        db.execute(qry)
        db.commit()



        return {
                "status": "success",
                "referenceDetails": referralDetails.ref_id,
                "status changed to": status
                    }
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Error referring member: {str(e)}"
        )


