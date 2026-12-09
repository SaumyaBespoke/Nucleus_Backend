import logging
import uuid
from datetime import datetime, timedelta

import jwt
from fastapi import Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from sqlalchemy.orm import Session

from database import JWT_ALGORITHM, JWT_EXP_MINUTES, JWT_SECRET, get_db

# Central access levels. Login labels for 1, 2, and 3 stay the existing
# strings. Legacy level 4 logs in as Employee until the cleanup migration.
# Level 5 is HR Admin. Unknown levels are unsupported.
EMPLOYEE = 1
EMPLOYEE_ACCESS_LEVEL = EMPLOYEE
RECRUITER = 2
ORGANIZATION_ADMIN = 3
PAYROLL_ADMIN = 4
PAYROLL_ADMIN_ACCESS_LEVEL = PAYROLL_ADMIN
HR_ADMIN = 5
ACCESS_ROLES = {
    EMPLOYEE: "user",
    RECRUITER: "recruiter",
    ORGANIZATION_ADMIN: "admin",
    HR_ADMIN: "hr_admin",
}
_HR_ADMIN_REQUIRED = "HR Admin access is required"
_ACCOUNT_INACTIVE = "account is not active"
_OWN_ACCESS_LEVEL = "cannot change your own access level"
_AUTH_LOGGER = logging.getLogger("nucleus.auth")

# ``nc_user.deleted`` is the soft-delete flag. False is an active login.
# True and null are not active. ``nc_user.status`` is a separate integer
# and is not an authorization flag.

# Using PBKDF2 
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")

bearer_scheme = HTTPBearer(auto_error=True)

EMAIL_ONLY_LOGIN_ENV = "ALLOW_EMAIL_ONLY_LOGIN"


def email_only_login_allowed() -> bool:
    """Whether ``POST /user`` (sign-in with an email and no password) is enabled.

    Off unless ``ALLOW_EMAIL_ONLY_LOGIN`` is true. Use it only for local
    development and QA scripts; everyone else signs in with a password.
    """
    import os

    return os.getenv(EMAIL_ONLY_LOGIN_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


async def getUserDetails(
    credentials: HTTPAuthorizationCredentials = Security(bearer_scheme),
):
    """Extract token from Authorization: Bearer <token> and verify."""
    payload = verify_jwt_token(credentials.credentials)
    return payload  # {'member_id': ..., 'org_id': ...}




def create_jwt_token(member_email: str, member_id: str):
    payload = {
        "member_email":member_email,
        "member_id": member_id,
        "exp": datetime.utcnow() + timedelta(minutes=int(JWT_EXP_MINUTES))
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    return token



def verify_jwt_token(token: str):
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")



# Password hashing (PBKDF2)
def hash_password(password: str) -> str:
    """Hashing the password using PBKDF2-SHA256 (no 72-byte limit)"""
    return pwd_context.hash(password)




def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a password against the stored hash."""
    return pwd_context.verify(plain_password, hashed_password)




# A plain def (M-01): FastAPI runs it in a worker thread, so its database lookup never
# blocks the event loop that serves every other request.
def get_current_user(
    credentials: HTTPAuthorizationCredentials = Security(bearer_scheme),
    db: Session = Depends(get_db),
):
    """Verify the token and require an active ``nc_user`` row.

    The returned value is still the verified payload. The access level is
    read later from the database. A deleted login cannot use the token.
    """

    payload = verify_jwt_token(credentials.credentials)
    get_request_user(payload, db)
    return payload


def account_is_active(user) -> bool:
    """Return whether this login may call protected routes.

    Only ``deleted is False`` is active. ``status`` is not consulted.
    """

    return user is not None and user.deleted is False


def get_request_user(current_user: dict, db):
    """
    Resolve and return the authenticated user record from database.

    A missing row and a deleted row are both rejected. The decision uses
    the stored ``deleted`` flag, not ``status`` and not a request field.
    """
    from models.user import nc_user

    if not isinstance(current_user, dict) or "member_id" not in current_user:
        raise HTTPException(status_code=401, detail="Invalid user")
    user = db.query(nc_user).filter(nc_user.user_id == current_user["member_id"]).first()
    if not user:
        raise HTTPException(status_code=401, detail="Invalid user")
    if not account_is_active(user):
        raise HTTPException(status_code=401, detail=_ACCOUNT_INACTIVE)
    return user


def effective_access_level(access_level: int) -> int:
    return EMPLOYEE if access_level == PAYROLL_ADMIN else access_level


def access_name(access_level: int) -> str:
    """Return the login label for a known access level.

    An unknown level is ``unsupported``. It is not reported as admin.
    """

    return ACCESS_ROLES.get(effective_access_level(access_level), "unsupported")


def require_roles(current_user: dict, db, allowed_access_levels: tuple[int, ...]):
    """
    Ensure authenticated user has one of the allowed access levels.
    Returns resolved user record for reuse in endpoints.

    The level is read from ``nc_user`` for the token's ``member_id``.
    Request bodies and query parameters are not consulted.
    """
    user = get_request_user(current_user, db)
    if effective_access_level(user.accessLevel) not in allowed_access_levels:
        raise HTTPException(status_code=403, detail="Access denied")
    return user


def is_hr_admin(session, user_id: uuid.UUID) -> bool:
    """Return whether the stored user is an active HR Admin.

    The value is ``nc_user.accessLevel``. A missing user, a deleted user,
    and every level other than HR Admin are false.
    """

    from models.user import nc_user

    if type(user_id) is not uuid.UUID:
        return False
    user = session.get(nc_user, user_id)
    return (
        user is not None
        and user.deleted is False
        and user.accessLevel == HR_ADMIN
    )


def lock_hr_admin(session, user_id: uuid.UUID, forbidden: type[Exception]) -> uuid.UUID:
    """Lock the user row and accept only an active HR Admin.

    The lock is held until the caller commits. A concurrent change to
    ``accessLevel`` waits, then this check reads the committed value.
    """

    from sqlalchemy import select

    from models.user import nc_user

    if type(user_id) is not uuid.UUID:
        raise forbidden(_HR_ADMIN_REQUIRED)
    statement = (
        select(nc_user)
        .where(nc_user.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        statement = statement.with_for_update()
    user = session.scalars(statement).one_or_none()
    if user is None or user.deleted is not False or user.accessLevel != HR_ADMIN:
        raise forbidden(_HR_ADMIN_REQUIRED)
    return user.user_id


def assign_access_level(
    session,
    *,
    actor_user_id: uuid.UUID,
    target_user_id: uuid.UUID,
    access_level: int,
):
    """Set one existing user's access level.

    The actor must be an active Organization Admin and must not be the
    target. The target must exist and must not be deleted. Only the
    levels in ``ACCESS_ROLES`` are accepted. The actor id is the resolved
    login, never a value taken from the request body.
    """

    from sqlalchemy import select

    from models.user import nc_user

    if type(actor_user_id) is not uuid.UUID or type(target_user_id) is not uuid.UUID:
        raise HTTPException(status_code=401, detail="Invalid user")
    if access_level not in ACCESS_ROLES:
        raise HTTPException(status_code=422, detail="unsupported access level")
    actor = _lock_user(session, select, nc_user, actor_user_id)
    if (
        actor is None
        or not account_is_active(actor)
        or actor.accessLevel != ORGANIZATION_ADMIN
    ):
        raise HTTPException(status_code=403, detail="Access denied")
    if actor.user_id == target_user_id:
        raise HTTPException(status_code=403, detail=_OWN_ACCESS_LEVEL)
    target = _lock_user(session, select, nc_user, target_user_id)
    if target is None or not account_is_active(target):
        raise HTTPException(status_code=404, detail="user does not exist")
    previous = target.accessLevel
    if previous != access_level:
        target.accessLevel = access_level
        target.updated_by = actor.user_id
        _AUTH_LOGGER.info(
            "access level changed actor=%s target=%s from=%s to=%s",
            actor.user_id,
            target.user_id,
            previous,
            access_level,
        )
    return target


def _lock_user(session, select, user_model, user_id: uuid.UUID):
    statement = (
        select(user_model)
        .where(user_model.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def hr_admin_user_ids(session) -> tuple[uuid.UUID, ...]:
    """Return active HR Admin logins in user-id order."""

    from sqlalchemy import select

    from models.user import nc_user

    return tuple(
        session.scalars(
            select(nc_user.user_id)
            .where(
                nc_user.accessLevel == HR_ADMIN,
                nc_user.deleted.is_(False),
            )
            .order_by(nc_user.user_id)
        ).all()
    )

