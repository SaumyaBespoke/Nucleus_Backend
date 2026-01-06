from passlib.context import CryptContext
from uuid import uuid4
from datetime import datetime
import jwt
from datetime import datetime, timedelta
from fastapi import Depends, Header, HTTPException
from database import JWT_ALGORITHM, JWT_EXP_MINUTES, JWT_SECRET

# Using PBKDF2 
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")

async def getUserDetails(authorization: str = Header(...)):
    """Extract token from header and verify"""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid authorization header")
    token = authorization.split(" ")[1]
    payload = verify_jwt_token(token)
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




async def get_current_user(authorization: str = Header(...)):
    """Extract token from header and verify"""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid authorization header")
    token = authorization.split(" ")[1]
    payload = verify_jwt_token(token)
    return payload  

