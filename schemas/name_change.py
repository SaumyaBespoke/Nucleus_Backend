from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class NameChangeCreate(BaseModel):
    firstName: str
    middleName: Optional[str] = None
    lastName: str
    employeeNote: Optional[str] = Field(default=None, max_length=500)

    @field_validator("firstName", "middleName", "lastName", "employeeNote")
    @classmethod
    def strip_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def require_names(self):
        if not self.firstName or not self.lastName:
            raise ValueError("firstName and lastName are required")
        return self


class NameChangeDecision(BaseModel):
    decisionNote: Optional[str] = Field(default=None, max_length=500)

    @field_validator("decisionNote")
    @classmethod
    def strip_note(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class NameChangeRequestData(BaseModel):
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


class NameChangeResponse(BaseModel):
    status: str = "success"
    message: str
    request: NameChangeRequestData


class NameChangeListResponse(BaseModel):
    status: str = "success"
    requests: List[NameChangeRequestData]
