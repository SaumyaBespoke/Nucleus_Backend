from datetime import date
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from schemas.common import require_any


class ExperienceCreate(BaseModel):
    employer: str = Field(min_length=1, max_length=200)
    designation: str = Field(min_length=1, max_length=150)
    start_date: date
    end_date: Optional[date] = None
    currently_working: bool = False
    location: Optional[str] = Field(default=None, max_length=100)
    document_id: Optional[UUID] = None

    @model_validator(mode="after")
    def dates(self):
        if self.currently_working and self.end_date is not None:
            raise ValueError("end_date must be empty when currently_working is true")
        if not self.currently_working and self.end_date is None:
            raise ValueError("end_date is required unless currently_working is true")
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("end_date cannot be before start_date")
        return self


class ExperienceUpdate(BaseModel):
    tid: UUID
    employer: Optional[str] = Field(default=None, max_length=200)
    designation: Optional[str] = Field(default=None, max_length=150)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    currently_working: Optional[bool] = None
    location: Optional[str] = Field(default=None, max_length=100)
    document_id: Optional[UUID] = None

    @model_validator(mode="after")
    def at_least_one(self):
        return require_any(self, ignore=("tid",))


class ExperienceData(BaseModel):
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


class ExperienceListResponse(BaseModel):
    status: str
    message: str
    previousEmployment: list[ExperienceData]


class ExperienceWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    tid: str
