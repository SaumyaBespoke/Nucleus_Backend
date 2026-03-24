from pydantic import BaseModel, EmailStr, UUID4
from datetime import datetime
from typing import Optional


class employeeDetails(BaseModel):

    firstName: str
    middleName:str
    lastName: str
    dob: datetime
    gender: str
    bloodGroup: str
    maritalStatus: str
    nationality: str
    profilephotograph: bool


class postcontactDetails(BaseModel):

    employee_code: int
    job_code: UUID4
    personal_email: EmailStr
    mobile_number: str
    alternate_contact_number: str
    current_address_line1: str
    current_address_line2: str
    current_city: str
    current_state: str
    current_country: str
    current_postal_code:int
    permanent_address_line1: str
    permanent_address_line2: str
    permanent_city: str
    permanent_state: str
    permanent_country: str
    permanent_postal_code: str
    emergency_contact_name: str
    emergency_contact_relationship:  str
    emergency_contact_number: str
    preferred_communication_language:  str
    created_by: UUID4
    updated_by: UUID4
    