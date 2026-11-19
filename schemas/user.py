from pydantic import BaseModel, ConfigDict, EmailStr, UUID4
from typing import Optional
from datetime import datetime

class memberLogin(BaseModel):
    member_email: EmailStr
    
    
class createUser(BaseModel):
    accessLevel: int
    member_email: EmailStr
    member_password: str  # Password should be a string (will be hashed before storing)
    firstName: str
    lastName: str
    status: int
    crby: Optional[UUID4] = None 
    deleted: bool = False

class LoginWithPassword(BaseModel):
    member_email : EmailStr
    member_password : str


class AccessLevelUpdate(BaseModel):
    """New access level for an existing user.

    The target user comes from the route. This body has no actor id.
    """

    model_config = ConfigDict(extra="forbid")
    accessLevel: int