from passlib.context import CryptContext
from uuid import uuid4
from datetime import datetime
import jwt
from datetime import datetime, timedelta
from fastapi import HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from database import JWT_ALGORITHM, JWT_EXP_MINUTES, JWT_SECRET

# Using PBKDF2 
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")

bearer_scheme = HTTPBearer(auto_error=True)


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




async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Security(bearer_scheme),
):
    """Extract token from Authorization: Bearer <token> and verify."""
    payload = verify_jwt_token(credentials.credentials)
    return payload


def get_request_user(current_user: dict, db):
    """
    Resolve and return the authenticated user record from database.
    """
    from models.user import nc_user

    user = db.query(nc_user).filter(nc_user.user_id == current_user["member_id"]).first()
    if not user:
        raise HTTPException(status_code=401, detail="Invalid user")
    return user


def require_roles(current_user: dict, db, allowed_access_levels: tuple[int, ...]):
    """
    Ensure authenticated user has one of the allowed access levels.
    Returns resolved user record for reuse in endpoints.
    """
    user = get_request_user(current_user, db)
    if user.accessLevel not in allowed_access_levels:
        raise HTTPException(status_code=403, detail="Access denied")
    return user

