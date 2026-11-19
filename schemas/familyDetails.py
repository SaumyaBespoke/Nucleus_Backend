from datetime import date
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from schemas.common import require_any
from schemas.lookups import GENDERS, RELATIONS


class FamilyCreate(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    relation_type: str
    dob: date
    gender: str
    dependent: bool = False
    phone: Optional[str] = Field(default=None, max_length=20)
    occupation: Optional[str] = Field(default=None, max_length=100)
    address: Optional[str] = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def closed_sets(self):
        if self.relation_type not in RELATIONS:
            raise ValueError("Invalid relation_type")
        if self.gender not in GENDERS:
            raise ValueError("Invalid gender")
        return self


class FamilyUpdate(BaseModel):
    tid: UUID
    full_name: Optional[str] = Field(default=None, max_length=100)
    relation_type: Optional[str] = None
    dob: Optional[date] = None
    gender: Optional[str] = None
    dependent: Optional[bool] = None
    phone: Optional[str] = Field(default=None, max_length=20)
    occupation: Optional[str] = Field(default=None, max_length=100)
    address: Optional[str] = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def closed_sets(self):
        require_any(self, ignore=("tid",))
        if self.relation_type is not None and self.relation_type not in RELATIONS:
            raise ValueError("Invalid relation_type")
        if self.gender is not None and self.gender not in GENDERS:
            raise ValueError("Invalid gender")
        return self


class FamilyData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    full_name: Optional[str] = None
    relation_type: Optional[str] = None
    dob: Optional[str] = None
    gender: Optional[str] = None
    dependent: bool = False
    phone: Optional[str] = None
    occupation: Optional[str] = None
    address: Optional[str] = None


class FamilyWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    familyDetails_ID: Optional[str] = None
    fd_id: Optional[str] = None


class FamilyListResponse(BaseModel):
    status: str
    message: str
    familyDetails: list[FamilyData]
