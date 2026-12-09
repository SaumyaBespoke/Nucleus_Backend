"""Earned-leave encashment tracking (no payroll). Quantities are decimal strings in JSON."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from schemas.leave_common import Quantity


class EncashmentRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_encashment_id: uuid.UUID
    quantity: Quantity
    position_before: Quantity
    pending_before: Quantity
    position_after: Quantity
    pending_after: Quantity
    actor_name: str | None = None
    note: str | None = None
    created_at: datetime


class EncashmentSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_code: uuid.UUID
    employee_name: str
    employee_code: int | None = None
    position: Quantity               # total EL held (available + reserved), all years
    available: Quantity
    reserved: Quantity
    maximum: Quantity                # 60
    pending_encashment: Quantity     # max(0, position - 60)
    encashable: Quantity             # pending days not held by pending leave requests
    encashed_total: Quantity
    history: list[EncashmentRecordResponse] = []
    policy_note: str = ""


class MarkEncashedBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: Quantity
    # The pending quantity the HR Admin was shown; a different current value is refused (409).
    expected_pending: Quantity
    # Unique per intended action (e.g. a UUID generated when the dialog opens).
    request_key: str = Field(min_length=1, max_length=150)
    note: str | None = Field(default=None, max_length=500)


class MarkEncashedResponse(BaseModel):
    status: str                      # "posted" or "replayed"
    record: EncashmentRecordResponse
    summary: EncashmentSummaryResponse
