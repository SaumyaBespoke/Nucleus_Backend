"""Responses for employment facts and HR policy documents."""

import uuid
from datetime import date

from pydantic import BaseModel


class EmploymentFactsResponse(BaseModel):
    job_code: uuid.UUID
    date_of_joining: date | None
    last_working_date: date | None
    reporting_manager_user_id: uuid.UUID | None
    active: bool
    user_status: int | None


class PolicyDocumentResponse(BaseModel):
    file_id: str
    name: str
    mime_type: str
    modified_at: str | None


class PolicyDocumentTextResponse(PolicyDocumentResponse):
    text: str
