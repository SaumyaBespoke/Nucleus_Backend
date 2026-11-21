from datetime import date
from typing import Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from schemas.common import require_any
from schemas.lookups import (
    BLOOD_GROUPS,
    GENDERS,
    MARITAL_STATUSES,
    validate_alternate_phone,
    validate_postal,
    validate_primary_phone,
)


class SelfServiceContactUpdate(BaseModel):
    """Approved employee self-service contact fields only."""

    model_config = ConfigDict(extra="forbid")

    personal_email: Optional[EmailStr] = None
    mobile_number: Optional[str] = None
    alternate_contact_number: Optional[str] = None
    current_address_line1: Optional[str] = Field(default=None, max_length=255)
    current_address_line2: Optional[str] = Field(default=None, max_length=255)
    current_city: Optional[str] = Field(default=None, max_length=100)
    current_state: Optional[str] = Field(default=None, max_length=100)
    current_country: Optional[str] = Field(default=None, max_length=100)
    current_postal_code: Optional[str] = None
    same_as_current: Optional[bool] = None
    permanent_address_line1: Optional[str] = Field(default=None, max_length=255)
    permanent_address_line2: Optional[str] = Field(default=None, max_length=255)
    permanent_city: Optional[str] = Field(default=None, max_length=100)
    permanent_state: Optional[str] = Field(default=None, max_length=100)
    permanent_country: Optional[str] = Field(default=None, max_length=100)
    permanent_postal_code: Optional[str] = None

    @field_validator("mobile_number")
    @classmethod
    def mobile_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_primary_phone(value)

    @field_validator("alternate_contact_number")
    @classmethod
    def alternate_ok(cls, value: Optional[str]) -> Optional[str]:
        return validate_alternate_phone(value)

    @field_validator("current_postal_code", "permanent_postal_code")
    @classmethod
    def postal_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_postal(value)

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self)


class SelfServiceDemographicsUpdate(BaseModel):
    """Approved employee self-service demographic fields only (not name/DOB/nationality)."""

    model_config = ConfigDict(extra="forbid")

    gender: Optional[str] = None
    bloodGroup: Optional[str] = None
    maritalStatus: Optional[str] = None
    spouseName: Optional[str] = None
    marriageDate: Optional[date] = None

    @field_validator("gender")
    @classmethod
    def gender_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in GENDERS:
            raise ValueError("Invalid gender")
        return value

    @field_validator("bloodGroup")
    @classmethod
    def blood_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in BLOOD_GROUPS:
            raise ValueError("Invalid blood group")
        return value

    @field_validator("maritalStatus")
    @classmethod
    def marital_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in MARITAL_STATUSES:
            raise ValueError("Invalid marital status")
        return value

    @field_validator("spouseName")
    @classmethod
    def spouse_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self)


class DemographicsData(BaseModel):
    job_code: str
    employee_code: int
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    marital_status: Optional[str] = None
    spouse_name: Optional[str] = None
    marriage_date: Optional[str] = None


class DemographicsResponse(BaseModel):
    status: str
    message: str
    member_id: str
    job_code: str
    demographics: DemographicsData
