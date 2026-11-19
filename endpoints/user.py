import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from database import get_db
from models.user import nc_user
from schemas.user import AccessLevelUpdate, LoginWithPassword, createUser, memberLogin
from security import (
    ACCESS_ROLES,
    ORGANIZATION_ADMIN,
    access_name,
    account_is_active,
    assign_access_level,
    create_jwt_token,
    get_current_user,
    hash_password,
    require_roles,
    verify_password,
)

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
        if not account_is_active(user_record):
            raise HTTPException(status_code=401, detail="account is not active")
        
        access = access_name(user_record.accessLevel)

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
    

    except HTTPException:
        raise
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
        if not account_is_active(memberDetails):
            raise HTTPException(status_code=401, detail="account is not active")

        access = access_name(memberDetails.accessLevel)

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

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))






# Working.  
# --------------------------------------Creating user------------------------------------------
@router.post("/create-user")
def createUser(member: createUser,current_user: dict = Depends(get_current_user), db: Session = Depends(get_db)):

    try:
        require_roles(current_user, db, (ORGANIZATION_ADMIN,))
        if member.accessLevel not in ACCESS_ROLES:
            raise HTTPException(status_code=422, detail="unsupported access level")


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

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/users/{user_id}/access-level")
def update_access_level(
    user_id: uuid.UUID,
    body: AccessLevelUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Change the stored access level of an existing user.

    Only an Organization Admin can call this. The actor is the token's
    user. The path identifies the target. A caller cannot change their
    own level.
    """

    try:
        actor = require_roles(current_user, db, (ORGANIZATION_ADMIN,))
        updated = assign_access_level(
            db,
            actor_user_id=actor.user_id,
            target_user_id=user_id,
            access_level=body.accessLevel,
        )
        db.commit()
        return {
            "member_id": str(updated.user_id),
            "accessLevel": updated.accessLevel,
            "access": access_name(updated.accessLevel),
            "updated_by": None if updated.updated_by is None else str(updated.updated_by),
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


