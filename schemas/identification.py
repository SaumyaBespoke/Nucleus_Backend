from datetime import date
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from schemas.common import require_any
from schemas.lookups import EXPIRING_ID_TYPES, ID_TYPES, normalize_id


class IdentificationCreate(BaseModel):
    id_type: str
    id_number: str
    issue_date: Optional[date] = None
    expiry_date: Optional[date] = None
    issuing_authority: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def normalize(self):
        if self.id_type not in ID_TYPES:
            raise ValueError("Invalid id_type")
        self.id_number = normalize_id(self.id_type, self.id_number)
        if self.id_type in EXPIRING_ID_TYPES and self.expiry_date is None:
            raise ValueError("expiry_date is required for this id type")
        return self


class IdentificationUpdate(BaseModel):
    tid: UUID
    id_number: Optional[str] = None
    issue_date: Optional[date] = None
    expiry_date: Optional[date] = None
    issuing_authority: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self, ignore=("tid",))


class IdentificationData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    id_type: str
    id_number: Optional[str] = None
    issue_date: Optional[str] = None
    expiry_date: Optional[str] = None
    issuing_authority: Optional[str] = None
    id_proof_flag: bool = False


class IdentificationListResponse(BaseModel):
    status: str
    message: str
    identification: list[IdentificationData]


class IdentificationWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    tid: str
