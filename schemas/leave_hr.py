"""HR leave maintenance bodies and responses."""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, field_validator

from schemas.leave_common import Quantity
from schemas.leave_requests import (
    ApplyLeaveBody,
    CancellationResponse,
    DecisionBody,
    DecisionResponse,
    LeaveTypeCode,
    Portion,
    SubmittedRequestResponse,
)


class ReviewerCreateBody(BaseModel):
    user_id: uuid.UUID


class ReviewerResponse(BaseModel):
    """Public reviewer membership. Audit columns stay off this response."""

    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    is_active: bool


class ExceptionBody(ApplyLeaveBody):
    job_code: uuid.UUID
    hr_exception_reason: str
    portion: Portion
    type_code: LeaveTypeCode


class ReverseBody(BaseModel):
    reason: str


class LeaveTypeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_type_id: uuid.UUID
    type_code: str
    annual_entitlement: Quantity


class PolicyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_policy_id: uuid.UUID
    version_number: int
    effective_from: date
    effective_to: date | None
    saturday_is_weekend: bool
    sunday_is_weekend: bool
    retroactive_window_days: int
    expiry_notice_lead_days: list[int] | None
    approval_reminder_after_days: int | None
    outbox_max_attempts: int | None
    outbox_backoff_seconds: int | None
    types: tuple[LeaveTypeResponse, ...]


def _raw_notice_days(value: object) -> list[int] | None:
    """Reject notice days before Pydantic coerces booleans or numeric strings."""

    if value is None:
        return None
    if type(value) is not list:
        raise ValueError("expiry_notice_lead_days must be a list of positive days or null")
    days: list[int] = []
    for item in value:
        if type(item) is bool or type(item) is not int or item <= 0:
            raise ValueError("expiry_notice_lead_days must contain positive integers")
        if item in days:
            raise ValueError("expiry_notice_lead_days must not contain duplicate days")
        days.append(item)
    return days


class OpenPolicyBody(BaseModel):
    effective_from: date
    entitlements: dict[LeaveTypeCode, Quantity]
    saturday_is_weekend: bool
    sunday_is_weekend: bool
    retroactive_window_days: int | None = None
    expiry_notice_lead_days: list[int] | None = None
    approval_reminder_after_days: int | None = None
    outbox_max_attempts: int | None = None
    outbox_backoff_seconds: int | None = None

    @field_validator("expiry_notice_lead_days", mode="before")
    @classmethod
    def _notice_days(cls, value: object) -> list[int] | None:
        return _raw_notice_days(value)


class PolicyPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expiry_notice_lead_days: list[int] | None = None
    approval_reminder_after_days: int | None = None
    outbox_max_attempts: int | None = None
    outbox_backoff_seconds: int | None = None

    @field_validator("expiry_notice_lead_days", mode="before")
    @classmethod
    def _notice_days(cls, value: object) -> list[int] | None:
        return _raw_notice_days(value)

    def changes(self) -> dict[str, object]:
        return self.model_dump(exclude_unset=True)


class HolidayBody(BaseModel):
    holiday_date: date
    holiday_name: str


class HolidayCorrectionBody(BaseModel):
    holiday_date: date
    holiday_name: str
    correction_reason: str


class HolidayResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    holiday_id: uuid.UUID
    holiday_date: date
    holiday_name: str
    is_current: bool
    supersedes_holiday_id: uuid.UUID | None
    correction_reason: str | None


class JoiningDateBody(BaseModel):
    date_of_joining: date | None


class EmploymentDatesBody(BaseModel):
    last_working_date: date | None = None
    reporting_manager_user_id: uuid.UUID | None = None

    def supplied(self) -> dict[str, object]:
        values: dict[str, object] = {}
        if "last_working_date" in self.model_fields_set:
            values["last_working_date"] = self.last_working_date
        if "reporting_manager_user_id" in self.model_fields_set:
            values["reporting_manager_user_id"] = self.reporting_manager_user_id
        return values


class EmploymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_code: uuid.UUID
    date_of_joining: date | None
    last_working_date: date | None
    reporting_manager_user_id: uuid.UUID | None


class AdjustmentBody(BaseModel):
    job_code: uuid.UUID
    type_code: LeaveTypeCode
    leave_year: int
    quantity: Quantity
    reason: str
    token: str
    credit_date: date | None = None
    leave_balance_bucket_id: uuid.UUID | None = None


class AdjustmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    status: str
    leave_balance_bucket_id: uuid.UUID
    leave_transaction_id: uuid.UUID
    quantity: Quantity


class BalanceReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_code: uuid.UUID
    leave_balance_id: uuid.UUID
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


class RequestReportResponse(BaseModel):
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
    is_hr_exception: bool


class LedgerReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    leave_transaction_id: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    entry_type: str
    credited_delta: Quantity
    reserved_delta: Quantity
    used_delta: Quantity
    expired_delta: Quantity
    transferred_delta: Quantity
    written_off_delta: Quantity
    actor_kind: str
    actor_user_id: uuid.UUID | None
    leave_request_code: uuid.UUID | None
    leave_balance_bucket_id: uuid.UUID
    idempotency_key: str
    reason: str | None
    created_at: datetime
