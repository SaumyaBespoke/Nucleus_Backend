from typing import Optional

from pydantic import BaseModel

from schemas.lookups import DOCUMENT_TYPES


class DocumentData(BaseModel):
    tid: str
    employee_code: int
    job_code: str
    document_type: str
    original_name: Optional[str] = None
    content_type: Optional[str] = None


class DocumentListResponse(BaseModel):
    status: str
    message: str
    documents: list[DocumentData]


class DocumentWriteResponse(BaseModel):
    status: str
    message: str
    tid: str


def parse_document_type(value: str) -> str:
    if value not in DOCUMENT_TYPES:
        raise ValueError("Invalid document_type")
    return value
