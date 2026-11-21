"""Typed confirmation results for employee profile self-service writes."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ConfirmedContactPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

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


class ConfirmedContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    contact: ConfirmedContactPayload
    verified_mobile_number: Optional[str] = None
    verified_personal_email: Optional[str] = None


class ConfirmedDemographicsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_code: str
    employee_code: int
    gender: Optional[str] = None
    blood_group: Optional[str] = None
    marital_status: Optional[str] = None
    spouse_name: Optional[str] = None
    marriage_date: Optional[str] = None


class ConfirmedDemographicsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    demographics: ConfirmedDemographicsPayload


class ConfirmedNameChangeRequestPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    job_code: str
    employee_user_id: str
    current_first_name: str
    current_middle_name: Optional[str] = None
    current_last_name: str
    proposed_first_name: str
    proposed_middle_name: Optional[str] = None
    proposed_last_name: str
    proposed_full_name: str
    status: str
    employee_note: Optional[str] = None
    decision_note: Optional[str] = None
    requested_at: Optional[str] = None
    decided_at: Optional[str] = None
    decided_by: Optional[str] = None


class ConfirmedNameChangeSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    submitted: Literal[True]
    request: ConfirmedNameChangeRequestPayload
    current_full_name: Optional[str] = None
    work_email: Optional[str] = None


class ConfirmedFamilyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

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


class ConfirmedFamilyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created: Literal[True]
    family: ConfirmedFamilyPayload


class ConfirmedFamilyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    family: ConfirmedFamilyPayload


class ConfirmedEmergencyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: str
    employee_code: int
    job_code: str
    contact_name: str
    relationship: str
    phone: str
    is_primary: bool


class ConfirmedEmergencyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created: Literal[True]
    emergency_contact: ConfirmedEmergencyPayload


class ConfirmedEmergencyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    emergency_contact: ConfirmedEmergencyPayload


class ConfirmedEducationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: str
    employee_code: int
    job_code: str
    institution: str
    degree: str
    specialization: Optional[str] = None
    start_year: int
    end_year: Optional[int] = None
    score: Optional[str] = None
    score_type: Optional[str] = None
    document_id: Optional[str] = None
    verification_status: str = "unverified"


class ConfirmedEducationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created: Literal[True]
    education: ConfirmedEducationPayload


class ConfirmedEducationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    education: ConfirmedEducationPayload


class ConfirmedExperiencePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: str
    employee_code: int
    job_code: str
    employer: str
    designation: str
    start_date: str
    end_date: Optional[str] = None
    currently_working: bool
    location: Optional[str] = None
    document_id: Optional[str] = None
    verification_status: str = "unverified"


class ConfirmedExperienceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created: Literal[True]
    previous_employment: ConfirmedExperiencePayload


class ConfirmedExperienceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    previous_employment: ConfirmedExperiencePayload


class ConfirmedNomineePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tid: str
    employee_code: int
    job_code: str
    family_tid: str
    scheme: str
    share_percent: int = Field(ge=1, le=100)
    guardian_name: Optional[str] = None


class ConfirmedNomineeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    created: Literal[True]
    nominee: ConfirmedNomineePayload


class ConfirmedNomineeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated: Literal[True]
    nominee: ConfirmedNomineePayload


class ConfirmedProfileDelete(BaseModel):
    """Soft-delete result for family, emergency, education, experience, or nominee."""

    model_config = ConfigDict(extra="forbid")

    tid: str
    deleted: Literal[True]


PROFILE_CONFIRMATION_MODELS = (
    ConfirmedContactUpdate,
    ConfirmedDemographicsUpdate,
    ConfirmedNameChangeSubmission,
    ConfirmedFamilyCreate,
    ConfirmedFamilyUpdate,
    ConfirmedEmergencyCreate,
    ConfirmedEmergencyUpdate,
    ConfirmedEducationCreate,
    ConfirmedEducationUpdate,
    ConfirmedExperienceCreate,
    ConfirmedExperienceUpdate,
    ConfirmedNomineeCreate,
    ConfirmedNomineeUpdate,
    ConfirmedProfileDelete,
)
