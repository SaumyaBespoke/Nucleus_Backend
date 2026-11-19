from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from schemas.common import require_any
from schemas.lookups import NOMINEE_SCHEMES


class NomineeCreate(BaseModel):
    family_tid: UUID
    scheme: str
    share_percent: int = Field(ge=1, le=100)
    guardian_name: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def scheme_ok(self):
        if self.scheme not in NOMINEE_SCHEMES:
            raise ValueError("scheme must be PF, GRATUITY, or INSURANCE")
        return self


class NomineeUpdate(BaseModel):
    tid: UUID
    family_tid: Optional[UUID] = None
    scheme: Optional[str] = None
    share_percent: Optional[int] = Field(default=None, ge=1, le=100)
    guardian_name: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def at_least_one(self):
        require_any(self, ignore=("tid",))
        if self.scheme is not None and self.scheme not in NOMINEE_SCHEMES:
            raise ValueError("scheme must be PF, GRATUITY, or INSURANCE")
        return self


class NomineeData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    family_tid: str
    scheme: str
    share_percent: int
    guardian_name: Optional[str] = None


class NomineeListResponse(BaseModel):
    status: str
    message: str
    nominees: list[NomineeData]


class NomineeWriteResponse(BaseModel):
    status: str
    message: str
    member_id: str
    tid: str
