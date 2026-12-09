import logging
import secrets
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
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
from services.rate_limit import limiter
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()

_LOGIN_FAILED = "Invalid email or password"
_TOO_MANY_SIGN_INS = "Too many sign-in attempts. Please wait a few minutes and try again."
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
def _dummy_hash() -> str:
    """A real hash of a random secret, checked when no account matches (equal timing)."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    return _DUMMY_HASH


_DUMMY_HASH: str | None = None


@router.post("/userlogin")
def getUserDetails(member: LoginWithPassword, request: Request, db: Session = Depends(get_db)):
    """Sign in with an email and password. A wrong email and a wrong password get the same answer.

    Rate limited (H-02): the password is always checked first and a correct one is always
    accepted (and clears the email's failure count), so knowing someone's email cannot lock
    them out. Wrong passwords beyond the email's threshold get 429; unknown emails are
    counted the same way, so the answers never reveal which emails are registered.
    """
    source = request.client.host if request.client else None
    flood = limiter.check_login_source(source)
    if not flood.allowed:
        raise HTTPException(status_code=429, detail=_TOO_MANY_SIGN_INS,
                            headers={"Retry-After": str(flood.retry_after)})
    try:
        memberDetails = db.query(nc_user).filter(nc_user.emailID == member.member_email).first()
        stored = str(memberDetails.password) if memberDetails and memberDetails.password else None
        # Always run one password check, so an unknown email takes as long as a wrong password.
        matches = verify_password(str(member.member_password), stored or _dummy_hash())
        if stored is None or not matches:
            failure = limiter.login_failed(member.member_email)
            if not failure.allowed:
                raise HTTPException(status_code=429, detail=_TOO_MANY_SIGN_INS,
                                    headers={"Retry-After": str(failure.retry_after)})
            raise HTTPException(status_code=401, detail=_LOGIN_FAILED)
        # Only after a correct password: telling the owner their account is inactive leaks nothing.
        if not account_is_active(memberDetails):
            raise HTTPException(status_code=401, detail="account is not active")
        limiter.login_succeeded(member.member_email)
        return _login_response(memberDetails)
    except HTTPException:
        raise
    except Exception:
        _LOGIN_LOGGER.exception("password sign-in failed")
        raise HTTPException(status_code=500, detail="Sign-in is temporarily unavailable.")


class GoogleLogin(BaseModel):
    """Only Google's signed ID token; identity, role and access are never accepted from the client."""

    model_config = ConfigDict(extra="forbid")

    id_token: str = Field(min_length=20, max_length=8192)


@router.post("/userlogin/google")
def google_login(body: GoogleLogin, request: Request, db: Session = Depends(get_db)):
    """Sign an existing Nucleus user in with a verified Google identity (audit H-12).

    Called server-to-server by the frontend's NextAuth after Google sign-in. The token's
    signature, issuer, audience and ``email_verified`` are checked, the email is mapped to
    exactly one active Nucleus login, and the same JWT and access label as password login are
    returned. Unknown, ambiguous and inactive accounts all get the same refusal; no account is
    created.
    """
    from services.google_signin import (
        GoogleSignInRefused,
        matching_account,
        verify_google_id_token,
    )

    source = request.client.host if request.client else None
    flood = limiter.check_login_source(source)
    if not flood.allowed:
        raise HTTPException(status_code=429, detail=_TOO_MANY_SIGN_INS,
                            headers={"Retry-After": str(flood.retry_after)})
    try:
        identity = verify_google_id_token(body.id_token)
        account = matching_account(db, identity)
        return _login_response(account)
    except GoogleSignInRefused as refused:
        _LOGIN_LOGGER.info("Google sign-in refused: %s", refused.reason)
        raise HTTPException(status_code=refused.status_code, detail=refused.detail)
    except HTTPException:
        raise
    except Exception:
        _LOGIN_LOGGER.exception("Google sign-in failed")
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


