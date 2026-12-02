"""Employee and manager leave request bodies and responses."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from schemas.leave_common import Quantity

Portion = Literal["full", "first_half", "second_half"]
LeaveTypeCode = Literal["EL"]


class ApplyLeaveBody(BaseModel):
    type_code: LeaveTypeCode
    start_date: date
    end_date: date
    portion: Portion
    reason: str | None = None


class CancelLeaveBody(BaseModel):
    session_ids: list[uuid.UUID]
    reason: str


class DecisionBody(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def reject_requires_reason(self) -> "DecisionBody":
        if self.decision == "reject" and (
            self.reason is None or self.reason.strip() == ""
        ):
            raise ValueError("reason is required when rejecting")
        return self


class SessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Quantity


class SubmittedRequestResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    start_date: date
    end_date: date
    total_quantity: Quantity
    is_retroactive: bool
    is_hr_exception: bool
    sessions: tuple[SessionResponse, ...]


class CancelledSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_day_id: uuid.UUID
    leave_cancellation_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Quantity


class CancellationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_cancellation_id: uuid.UUID
    leave_request_code: uuid.UUID
    status: str
    actor_kind: str
    is_after_start: bool
    sessions: tuple[CancelledSessionResponse, ...]


class HistorySessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Quantity
    blocks_calendar: bool


class HistoryItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    submitted_by_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Quantity
    submitted_at: datetime
    sessions: tuple[HistorySessionResponse, ...]


class ActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_action_id: uuid.UUID
    action_type: str
    actor_user_id: uuid.UUID
    actor_kind: str
    comment: str | None
    reason: str | None
    created_at: datetime


class CancellationSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_cancellation_day_id: uuid.UUID
    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Quantity


class RequestCancellationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_cancellation_id: uuid.UUID
    requested_by_user_id: uuid.UUID
    actor_kind: str
    reason: str
    is_after_start: bool
    created_at: datetime
    sessions: tuple[CancellationSessionResponse, ...]


class RequestDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    submitted_by_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Quantity
    submitted_at: datetime
    reason: str | None
    is_retroactive: bool
    is_hr_exception: bool
    hr_exception_reason: str | None
    decided_at: datetime | None
    sessions: tuple[HistorySessionResponse, ...]
    actions: tuple[ActionResponse, ...]
    cancellations: tuple[RequestCancellationResponse, ...]


class BalanceResponse(BaseModel):
    """A balance snapshot without its buckets."""

    model_config = ConfigDict(from_attributes=True)

    leave_balance_id: uuid.UUID
    job_code: uuid.UUID
    leave_type_id: uuid.UUID
    type_code: str
    display_name: str
    leave_year: int
    entitled_quantity: Quantity
    accrued_quantity: Quantity
    credited_quantity: Quantity
    carried_in_quantity: Quantity
    reserved_quantity: Quantity
    used_quantity: Quantity
    expired_quantity: Quantity
    transferred_quantity: Quantity
    written_off_quantity: Quantity
    available_quantity: Quantity


class ApprovalSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Quantity
    blocks_calendar: bool


class ApprovalItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Quantity
    submitted_at: datetime
    sessions: tuple[ApprovalSessionResponse, ...]
    employee_name: str | None = None
    reason: str | None = None


class DecisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_request_code: uuid.UUID
    status: str
    applied: bool
    actor_kind: str | None
    action_type: str | None
    decided_at: datetime | None
    leave_request_action_id: uuid.UUID | None
