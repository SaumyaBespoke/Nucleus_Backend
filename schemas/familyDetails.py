from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional


class familyDetails(BaseModel):

    full_name: str
    relation_type: str
    dob: datetime
    gender: str
    dependent: bool
    


class updateFamilyDetails(BaseModel):

    tid: str
    full_name: str
    relation_type: str
    dob: datetime
    gender: str
    dependent: bool


