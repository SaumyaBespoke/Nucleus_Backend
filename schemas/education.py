from datetime import date
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from schemas.common import require_any
from schemas.lookups import SCORE_TYPES


class EducationCreate(BaseModel):
    institution: str = Field(min_length=1, max_length=200)
    degree: str = Field(min_length=1, max_length=150)
    specialization: Optional[str] = Field(default=None, max_length=150)
    start_year: int
    end_year: Optional[int] = None
    score: Optional[str] = Field(default=None, max_length=20)
    score_type: Optional[str] = None
    document_id: Optional[UUID] = None

    @model_validator(mode="after")
    def years(self):
        current = date.today().year
        for value in (self.start_year, self.end_year):
            if value is not None and (value < 1950 or value > current + 6):
                raise ValueError("year is out of range")
        if self.end_year is not None and self.end_year < self.start_year:
            raise ValueError("end_year cannot be before start_year")
        if self.score_type is not None and self.score_type not in SCORE_TYPES:
            raise ValueError("score_type must be percentage or cgpa")
        if (self.score is None) != (self.score_type is None):
            raise ValueError("score and score_type must be provided together")
        return self


class EducationUpdate(BaseModel):
    tid: UUID
    institution: Optional[str] = Field(default=None, max_length=200)
    degree: Optional[str] = Field(default=None, max_length=150)
    specialization: Optional[str] = Field(default=None, max_length=150)
    start_year: Optional[int] = None
    end_year: Optional[int] = None
    score: Optional[str] = Field(default=None, max_length=20)
    score_type: Optional[str] = None
    document_id: Optional[UUID] = None

    @model_validator(mode="after")
    def at_least_one(self):
        require_any(self, ignore=("tid",))
        if self.score_type is not None and self.score_type not in SCORE_TYPES:
            raise ValueError("score_type must be percentage or cgpa")
        return self


class EducationData(BaseModel):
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


class EducationListResponse(BaseModel):
    status: str
    message: str
    education: list[EducationData]


class EducationWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    tid: str
