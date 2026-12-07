"""Request and response contracts for the unified Nucleus assistant."""

from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import reduce
from operator import or_
import json
import uuid
from typing import Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from schemas.ai.profile_confirmations import PROFILE_CONFIRMATION_MODELS

HISTORY_LIMIT = 12


class AssistantChatTurn(BaseModel):
    """One message already visible in the assistant window."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(pattern=r"^(user|assistant)$")
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def text_must_contain_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("text must be a non-empty string")
        return stripped


class AssistantChatRequest(BaseModel):
    """The current message plus the turns already on screen."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    history: list[AssistantChatTurn] = Field(default_factory=list)
    conversation_id: Optional[UUID] = None

    @field_validator("message")
    @classmethod
    def message_must_contain_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message must be a non-empty string")
        return stripped

    @field_validator("history")
    @classmethod
    def keep_latest_turns(cls, value: list[AssistantChatTurn]) -> list[AssistantChatTurn]:
        return value[-HISTORY_LIMIT:]


class ConfirmationResponse(BaseModel):
    """A server-issued confirmation. The token is not a model argument."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=128)
    conversation_id: UUID
    expires_at: datetime
    preview: dict


class ConsumeConfirmationRequest(BaseModel):
    """The explicit confirmation submitted by the authenticated client."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=128)
    conversation_id: UUID
    # The leave reason typed on the Confirm card. Required for leave requests
    # confirmed from chat; ignored for every other action.
    reason: Optional[str] = Field(default=None, max_length=500)


class ConfirmedLeaveSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leave_request_day_id: UUID
    leave_date: date
    session: str
    quantity: str


class ConfirmedLeaveRequest(BaseModel):
    """The leave request created by a consumed confirmation."""

    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID
    job_code: UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: Optional[UUID] = None
    start_date: date
    end_date: date
    total_quantity: str
    is_retroactive: bool
    is_hr_exception: bool
    sessions: list[ConfirmedLeaveSession]


class ConfirmedLeaveCancellationSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leave_request_day_id: UUID
    leave_cancellation_day_id: UUID
    leave_date: date
    session: str
    quantity: str


class ConfirmedLeaveCancellation(BaseModel):
    """The cancellation recorded by a consumed confirmation."""

    model_config = ConfigDict(extra="forbid")

    leave_cancellation_id: UUID
    leave_request_code: UUID
    status: str
    actor_kind: str
    is_after_start: bool
    sessions: list[ConfirmedLeaveCancellationSession]


class ConfirmedLeaveDecision(BaseModel):
    """An approval or rejection that this confirmation applied."""

    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID
    status: str
    applied: bool
    actor_kind: str
    action_type: str
    decided_at: datetime
    leave_request_action_id: UUID


class ConfirmedEmploymentUpdate(BaseModel):
    """Employment fields stored by a consumed confirmation."""

    model_config = ConfigDict(extra="forbid")

    job_code: UUID
    date_of_joining: Optional[date]
    last_working_date: Optional[date]
    reporting_manager_user_id: Optional[UUID]


class ConfirmedPayrollPublication(BaseModel):
    """Payroll run state stored by a consumed publication."""

    model_config = ConfigDict(extra="forbid")

    payroll_run_code: UUID
    pay_period: str
    lifecycle_status: str
    published_payslip_count: int
    published_at: datetime


class ConfirmedHrAction(BaseModel):
    """An HR Admin / Super Admin action applied from chat (QA #22, #23, #24, #27)."""

    model_config = ConfigDict(extra="forbid")

    hr_action: Literal[
        "holiday_added",
        "holiday_corrected",
        "leave_balance_adjusted",
        "employee_created",
        "employee_updated",
        "removal_requested",
        "employee_removed",
        "removal_rejected",
    ]
    summary: str
    details: dict[str, Optional[Union[str, int, float, bool]]]


CONFIRMATION_RESULT_MODELS = (
    ConfirmedHrAction,
    ConfirmedLeaveRequest,
    ConfirmedLeaveCancellation,
    ConfirmedLeaveDecision,
    ConfirmedEmploymentUpdate,
    ConfirmedPayrollPublication,
    *PROFILE_CONFIRMATION_MODELS,
)

ConfirmationResult = Union[CONFIRMATION_RESULT_MODELS]  # type: ignore[valid-type]
ConfirmationResultAdapter = TypeAdapter(ConfirmationResult)
# Keep a PEP-604 union for FastAPI response_model annotations.
ConfirmationResultUnion = reduce(or_, CONFIRMATION_RESULT_MODELS)


def validate_confirmation_result(result) -> dict:
    """Validate a handler result against the consume-endpoint response union.

    Returns a dict suitable for FastAPI response_model serialization. Raises
    pydantic.ValidationError when the handler payload cannot be returned.
    """
    model = ConfirmationResultAdapter.validate_python(result)
    return model.model_dump()


class PayslipActionResponse(BaseModel):
    """Structured payslip view/download action for the chat client."""

    model_config = ConfigDict(extra="forbid")

    intent: str = Field(pattern=r"^(view_payslip|download_payslip)$")
    payslip_code: UUID
    pay_period: Optional[str] = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    has_document: bool = False


class HrLeaveRequestItem(BaseModel):
    """A safe, structured HR leave request for the chat interface."""

    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID
    employee_name: Optional[str] = None
    employee_code: Optional[int] = None
    reason: Optional[str] = None
    type_code: str
    start_date: date
    end_date: date
    total_quantity: Decimal
    status: str
    routed_to: str
    is_hr_exception: bool = False


class HrLeaveRequestsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[HrLeaveRequestItem]
    truncated: bool = False

class NameChangeRequestItem(BaseModel):
    """A safe, structured name-change request for the chat interface."""

    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    status: str
    proposed_full_name: str
    proposed_first_name: str
    proposed_middle_name: Optional[str] = None
    proposed_last_name: str
    current_first_name: str
    current_last_name: str
    employee_note: Optional[str] = None
    decision_note: Optional[str] = None
    requested_at: Optional[str] = None


class NameChangeRequestsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requests: list[NameChangeRequestItem]

class ManagerApprovalSession(BaseModel):
    model_config = ConfigDict(extra="ignore")

    leave_request_day_id: UUID
    leave_date: date
    session: str
    quantity: str
    blocks_calendar: Optional[bool] = None

    @field_validator("quantity", mode="before")
    @classmethod
    def _quantity_text(cls, value):
        return str(value)


class ManagerApprovalItem(BaseModel):
    """One leave request assigned to the signed-in approver (QA #16)."""

    model_config = ConfigDict(extra="ignore")

    leave_request_code: UUID
    job_code: UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: Optional[UUID] = None
    start_date: date
    end_date: date
    total_quantity: str
    submitted_at: Optional[datetime] = None
    employee_name: Optional[str] = None
    reason: Optional[str] = None
    sessions: list[ManagerApprovalSession] = Field(default_factory=list)

    @field_validator("total_quantity", mode="before")
    @classmethod
    def _total_text(cls, value):
        return str(value)


class ManagerLeaveApprovalsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[ManagerApprovalItem]
    truncated: bool = False


class TeamMemberItem(BaseModel):
    """One direct report for the chat's team cards (QA #20)."""

    model_config = ConfigDict(extra="ignore")

    user_id: UUID
    name: str
    job_title: Optional[str] = None
    work_email: Optional[str] = None
    employee_code: Optional[int] = None
    date_of_joining: Optional[date] = None


class TeamMembersResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    members: list[TeamMemberItem]
    count: int = 0


class TeamBalanceRow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type_code: str
    display_name: Optional[str] = None
    entitled_quantity: Optional[str] = None
    accrued_quantity: Optional[str] = None
    used_quantity: Optional[str] = None
    pending_quantity: Optional[str] = None
    available_quantity: Optional[str] = None


class TeamBalanceMember(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_id: UUID
    name: str
    balances: list[TeamBalanceRow] = Field(default_factory=list)


class TeamBalancesResponse(BaseModel):
    """Every direct report's leave balances in one layout (QA #26)."""

    model_config = ConfigDict(extra="ignore")

    leave_year: int
    members: list[TeamBalanceMember]


class AssistantChatResponse(BaseModel):
    """The assistant's final text and structured actions for this turn."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1)
    conversation_id: UUID
    confirmation: Optional[ConfirmationResponse] = None
    payslip_action: Optional[PayslipActionResponse] = None
    hr_leave_requests: Optional[HrLeaveRequestsResponse] = None
    name_change_requests: Optional[NameChangeRequestsResponse] = None
    manager_leave_approvals: Optional[ManagerLeaveApprovalsResponse] = None
    team_members: Optional[TeamMembersResponse] = None
    team_leave_balances: Optional[TeamBalancesResponse] = None
    # True when the chat should show an "Upload photo" button (QA #32).
    profile_photo_upload: bool = False


class CreateConversationResponse(BaseModel):
    """A newly issued conversation for the authenticated member."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID


class RecentConversationItem(BaseModel):
    """One of the member's recent conversations for the sidebar."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    title: str = Field(min_length=1, max_length=80)
    last_message_at: datetime


class RecentConversationsResponse(BaseModel):
    """The member's most recently active conversations, newest first."""

    model_config = ConfigDict(extra="forbid")

    conversations: list[RecentConversationItem]


class ConversationMessageItem(BaseModel):
    """One persisted user or assistant turn."""

    model_config = ConfigDict(extra="forbid")

    message_id: UUID
    role: str = Field(pattern=r"^(user|assistant)$")
    text: str = Field(min_length=1, max_length=4000)
    created_at: datetime


class ConversationHistoryResponse(BaseModel):
    """A paged slice of one owned conversation."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1, le=50)
    messages: list[ConversationMessageItem]


def dump_tool_result(value) -> str:
    """Encode a service result without provider-specific message types."""
    return json.dumps(_jsonable(value), default=str)


def _jsonable(value):
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date, uuid.UUID, Decimal)):
        return str(value)
    return value
