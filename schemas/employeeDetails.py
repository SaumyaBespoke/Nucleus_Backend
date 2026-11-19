from datetime import date
from typing import Optional

from pydantic import BaseModel, field_validator, model_validator

from schemas.common import require_any
from schemas.lookups import BLOOD_GROUPS, GENDERS, MARITAL_STATUSES, canonical_nationality


class EmployeeCreate(BaseModel):
    firstName: str
    middleName: Optional[str] = None
    lastName: str
    dob: date
    gender: str
    bloodGroup: str
    maritalStatus: str
    nationality: str
    fatherName: Optional[str] = None
    motherName: Optional[str] = None
    spouseName: Optional[str] = None
    marriageDate: Optional[date] = None
    isDisabled: bool = False
    disabilityDetail: Optional[str] = None
    consentGiven: bool = False

    @field_validator("gender")
    @classmethod
    def gender_ok(cls, value: str) -> str:
        if value not in GENDERS:
            raise ValueError("Invalid gender")
        return value

    @field_validator("bloodGroup")
    @classmethod
    def blood_ok(cls, value: str) -> str:
        if value not in BLOOD_GROUPS:
            raise ValueError("Invalid blood group")
        return value

    @field_validator("maritalStatus")
    @classmethod
    def marital_ok(cls, value: str) -> str:
        if value not in MARITAL_STATUSES:
            raise ValueError("Invalid marital status")
        return value

    @field_validator("nationality")
    @classmethod
    def nationality_ok(cls, value: str) -> str:
        return canonical_nationality(value)

    @field_validator("firstName", "middleName", "lastName", "fatherName", "motherName", "spouseName")
    @classmethod
    def strip_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def marriage_and_disability(self):
        if not self.firstName or not self.lastName:
            raise ValueError("firstName and lastName are required")
        if self.maritalStatus == "Married" and self.marriageDate is None:
            raise ValueError("marriageDate is required when marital status is Married")
        if not self.isDisabled:
            self.disabilityDetail = None
        return self


class EmployeeUpdate(BaseModel):
    firstName: Optional[str] = None
    middleName: Optional[str] = None
    lastName: Optional[str] = None
    dob: Optional[date] = None
    gender: Optional[str] = None
    bloodGroup: Optional[str] = None
    maritalStatus: Optional[str] = None
    nationality: Optional[str] = None
    fatherName: Optional[str] = None
    motherName: Optional[str] = None
    spouseName: Optional[str] = None
    marriageDate: Optional[date] = None
    isDisabled: Optional[bool] = None
    disabilityDetail: Optional[str] = None
    consentGiven: Optional[bool] = None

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

    @field_validator("nationality")
    @classmethod
    def nationality_ok(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return canonical_nationality(value)

    @field_validator("firstName", "middleName", "lastName", "fatherName", "motherName", "spouseName")
    @classmethod
    def strip_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self)


class EmployeePersonalData(BaseModel):
    job_code: str
    employee_code: int
    first_name: Optional[str] = None
    middle_name: Optional[str] = None
    last_name: Optional[str] = None
    full_name: Optional[str] = None
    dob: Optional[str] = None
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    marital_status: Optional[str] = None
    nationality: Optional[str] = None
    profile_photograph: Optional[str] = None
    work_email: Optional[str] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    spouse_name: Optional[str] = None
    marriage_date: Optional[str] = None
    is_disabled: bool = False
    disability_detail: Optional[str] = None
    consent_given: bool = False
    consent_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class ViewPersonalDetailsResponse(BaseModel):
    status: str
    data: EmployeePersonalData


class EmployeeUpsertResponse(BaseModel):
    status: str
    message: str
    member_id: str
    job_code: Optional[str] = None


class PhotoUploadResponse(BaseModel):
    status: str
    message: str
    profile_photograph: str
