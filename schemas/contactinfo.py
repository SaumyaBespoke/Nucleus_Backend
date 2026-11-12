from typing import Optional

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from schemas.common import require_any
from schemas.lookups import validate_alternate_phone, validate_postal, validate_primary_phone


class ContactCreate(BaseModel):
    personal_email: EmailStr
    mobile_number: str
    alternate_contact_number: Optional[str] = None
    current_address_line1: str = Field(min_length=1, max_length=255)
    current_address_line2: Optional[str] = Field(default=None, max_length=255)
    current_city: str = Field(min_length=1, max_length=100)
    current_state: str = Field(min_length=1, max_length=100)
    current_country: str = Field(min_length=1, max_length=100)
    current_postal_code: str
    same_as_current: bool = False
    permanent_address_line1: Optional[str] = Field(default=None, max_length=255)
    permanent_address_line2: Optional[str] = Field(default=None, max_length=255)
    permanent_city: Optional[str] = Field(default=None, max_length=100)
    permanent_state: Optional[str] = Field(default=None, max_length=100)
    permanent_country: Optional[str] = Field(default=None, max_length=100)
    permanent_postal_code: Optional[str] = None
    preferred_communication_language: str = Field(min_length=1, max_length=50)

    @field_validator("mobile_number")
    @classmethod
    def mobile_ok(cls, value: str) -> str:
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
    def permanent_required(self):
        if self.same_as_current:
            return self
        required = {
            "permanent_address_line1": self.permanent_address_line1,
            "permanent_city": self.permanent_city,
            "permanent_state": self.permanent_state,
            "permanent_country": self.permanent_country,
            "permanent_postal_code": self.permanent_postal_code,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(f"{', '.join(missing)} required unless same_as_current is true")
        return self


class ContactUpdate(BaseModel):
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
    preferred_communication_language: Optional[str] = Field(default=None, max_length=50)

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


class ContactData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    personal_email: Optional[str] = None
    mobile_number: Optional[str] = None
    alternate_contact_number: Optional[str] = None
    current_address_line1: Optional[str] = None
    current_address_line2: Optional[str] = None
    current_city: Optional[str] = None
    current_state: Optional[str] = None
    current_country: Optional[str] = None
    current_postal_code: Optional[str] = None
    permanent_address_line1: Optional[str] = None
    permanent_address_line2: Optional[str] = None
    permanent_city: Optional[str] = None
    permanent_state: Optional[str] = None
    permanent_country: Optional[str] = None
    permanent_postal_code: Optional[str] = None
    same_as_current: bool = False
    preferred_communication_language: Optional[str] = None


class ContactResponse(BaseModel):
    status: str
    message: str
    member_id: str
    job_code: str
    contactInfo: Optional[ContactData] = None
