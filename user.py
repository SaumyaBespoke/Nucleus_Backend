from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from typing import Optional
from database import get_db
from security import getUserDetails, create_jwt_token
from schemas.user import memberLogin
from models.user import nc_user

router = APIRouter()

@router.post("/user")
def get_events(member: memberLogin, db: Session = Depends(get_db)):
    # member is a Pydantic model, use attribute access (member.member_email) not dictionary access
    user_record = db.query(nc_user).filter(nc_user.emailID == member.member_email).first()
    
    if not user_record:
        raise HTTPException(
            status_code=404,
            detail=f"User with email {member.member_email} not found"
        )
    if user_record.accessLevel == 1:
        access = "user"
    elif user_record.accessLevel == 2:
        access = "recruiter"
    else:
        access = "admin"    
    
    print(user_record)
    # creating token for further use.
    jwtToken = create_jwt_token(str(member.member_email),str(user_record.user_id))

    # returning member_id, org_id and accesstoken
    return {
            "status": "success",
            "member_email": str(member.member_email),
            "access": access,
            "member_id": str(user_record.user_id),
            "access_token": jwtToken
        }