from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from datetime import datetime
from typing import Optional
from database import get_db
from security import get_current_user, create_jwt_token, verify_password, hash_password
from schemas.user import memberLogin, createUser, LoginWithPassword
from models.user import nc_user

router = APIRouter()

@router.post("/user")
def get_user(member: memberLogin, db: Session = Depends(get_db)):
    try:
        # member is a Pydantic model, use attribute access (member.member_email) not dictionary access
        user_record = db.query(nc_user).filter(nc_user.emailID == member.member_email).first()
        
        if not user_record:
            raise HTTPException(
                status_code=404,
                detail=f"User with email {member.member_email} not found"
            )
        
        # parsing access details.
        if user_record.accessLevel == 1:
            access = "user"
        elif user_record.accessLevel == 2:
            access = "recruiter"
        else:
            access = "admin"    
        
        # creating token for further use.
        jwtToken = create_jwt_token(str(member.member_email),str(user_record.user_id))

        # returning member_id, org_id and accesstoken
        return {
                "status": "success",
                "member_email": str(user_record.emailID),
                "access": access,
                "firstName": str(user_record.firstName),
                "lastName": str(user_record.lastName),
                "member_id": str(user_record.user_id),
                "access_token": jwtToken
            }
    

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))





# Working
# --------------------------------------User Login with Password------------------------------------------
@router.post("/userlogin")
def getUserDetails(member: LoginWithPassword, db: Session = Depends(get_db)):
    try:
        # fetching data from database using sqlAlchemy
        memberDetails = db.query(nc_user).filter(nc_user.emailID == member.member_email).first()
        # verifying password 
        if not memberDetails or not verify_password(str(member.member_password), str(memberDetails.password)):
                raise HTTPException(status_code=401, detail="Invalid email or password")
        

        # parsing access details.
        if memberDetails.accessLevel == 1:
            access = "user"
        elif memberDetails.accessLevel == 2:
            access = "recruiter"
        else:
            access = "admin"    
        
        # creating token for further use.
        jwtToken = create_jwt_token(str(memberDetails.emailID),str(memberDetails.user_id))

        # returning member_id, org_id and accesstoken
        return {
                "status": "success",
                "member_email": str(memberDetails.emailID),
                "access": access,
                "firstName": str(memberDetails.firstName),
                "lastName": str(memberDetails.lastName),
                "member_id": str(memberDetails.user_id),
                "access_token": jwtToken
            }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))






# Working.  
# --------------------------------------Creating user------------------------------------------
@router.post("/create-user")
def createUser(member: createUser,current_user: dict = Depends(get_current_user), db: Session = Depends(get_db)):

    try:
        # checking if the member trying to give access is an organization admin or not?
        member_details = db.query(nc_user).filter(nc_user.emailID == current_user["member_email"]).first()
        if member_details:
            if member_details.accessLevel != 3:
                raise HTTPException(status_code=403, detail="Access denied: only organization admin can create new users")
        else:
            raise HTTPException(status_code=403, detail="Access denied: only organization admin can create new users")


        # checking if the member trying to get access already has access?
        memberCheck = db.query(nc_user).filter(nc_user.emailID == member.member_email, nc_user.deleted == False).all()
        if memberCheck:
                raise HTTPException(status_code=400, detail="User already exists")

        # getting UUID and hashed password of the new member.
 
        hashed_password = hash_password(member.member_password)
        
        

        # creating data for sqlAlchemy
        NewMember = nc_user(
            accessLevel = member.accessLevel,
            emailID = member.member_email,
            password = hashed_password,
            firstName = member.firstName,
            lastName = member.lastName,
            status = 1,
            created_by = current_user["member_id"],
            created_at = datetime.utcnow(),
        )

        # Adding new member
        db.add(NewMember)
        db.commit()

        # returning the final result
        return {
                    "message": "User created successfully",
                    "member_id": str(NewMember.user_id),
                    "email": str(member.member_email),
                    "created_by": str(current_user["member_id"])
                }

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


