from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from schemas.common import require_any
from schemas.lookups import RELATIONS, validate_required_phone


class EmergencyCreate(BaseModel):
    contact_name: str = Field(min_length=1, max_length=100)
    relationship: str
    phone: str
    is_primary: bool = False

    @field_validator("phone")
    @classmethod
    def phone_ok(cls, value: str) -> str:
        return validate_required_phone(value)

    @field_validator("relationship")
    @classmethod
    def relation_ok(cls, value: str) -> str:
        if value not in RELATIONS:
            raise ValueError("Invalid relationship")
        return value


class EmergencyUpdate(BaseModel):
    tid: UUID
    contact_name: Optional[str] = Field(default=None, max_length=100)
    relationship: Optional[str] = None
    phone: Optional[str] = None
    is_primary: Optional[bool] = None

    @field_validator("phone")
    @classmethod
    def phone_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_required_phone(value)

    @field_validator("relationship")
    @classmethod
    def relation_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in RELATIONS:
            raise ValueError("Invalid relationship")
        return value

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self, ignore=("tid",))


class EmergencyData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    contact_name: str
    relationship: str
    phone: str
    is_primary: bool


class EmergencyListResponse(BaseModel):
    status: str
    message: str
    emergencyContacts: list[EmergencyData]


class EmergencyWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    tid: str
