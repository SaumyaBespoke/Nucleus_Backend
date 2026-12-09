import logging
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
    email_only_login_allowed,
    get_current_user,
    hash_password,
    require_roles,
    verify_password,
)
from error_handling import internal_error

router = APIRouter()

_LOGIN_FAILED = "Invalid email or password"
_LOGIN_LOGGER = logging.getLogger("nucleus.auth")


def _login_response(user_record) -> dict:
    """The sign-in payload the frontend stores: identity, access label and a JWT."""
    return {
        "status": "success",
        "member_email": str(user_record.emailID),
        "access": access_name(user_record.accessLevel),
        "firstName": str(user_record.firstName),
        "lastName": str(user_record.lastName),
        "member_id": str(user_record.user_id),
        "access_token": create_jwt_token(str(user_record.emailID), str(user_record.user_id)),
    }


@router.post("/user")
def get_user(member: memberLogin, db: Session = Depends(get_db)):
    """Sign in with an email only. DEVELOPMENT ONLY: disabled unless ALLOW_EMAIL_ONLY_LOGIN=true.

    Anyone who knows an email could otherwise act as that person, so production
    uses ``/userlogin`` (email and password). The answer never reveals whether
    an email exists.
    """
    if not email_only_login_allowed():
        raise HTTPException(
            status_code=403,
            detail="Email-only sign-in is disabled. Sign in with your email and password.",
        )
    try:
        user_record = db.query(nc_user).filter(nc_user.emailID == member.member_email).first()
        if not user_record or not account_is_active(user_record):
            raise HTTPException(status_code=401, detail=_LOGIN_FAILED)
        return _login_response(user_record)
    except HTTPException:
        raise
    except Exception:
        _LOGIN_LOGGER.exception("email-only sign-in failed")
        raise HTTPException(status_code=500, detail="Sign-in is temporarily unavailable.")


# --------------------------------------User Login with Password------------------------------------------
@router.post("/userlogin")
def getUserDetails(member: LoginWithPassword, db: Session = Depends(get_db)):
    """Sign in with an email and password. A wrong email and a wrong password get the same answer."""
    try:
        memberDetails = db.query(nc_user).filter(nc_user.emailID == member.member_email).first()
        if (
            not memberDetails
            or not memberDetails.password
            or not verify_password(str(member.member_password), str(memberDetails.password))
        ):
            raise HTTPException(status_code=401, detail=_LOGIN_FAILED)
        # Only after a correct password: telling the owner their account is inactive leaks nothing.
        if not account_is_active(memberDetails):
            raise HTTPException(status_code=401, detail="account is not active")
        return _login_response(memberDetails)
    except HTTPException:
        raise
    except Exception:
        _LOGIN_LOGGER.exception("password sign-in failed")
        raise HTTPException(status_code=500, detail="Sign-in is temporarily unavailable.")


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
        raise internal_error("Error creating user", e) from e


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
        raise internal_error("Error updating access level", e) from e


