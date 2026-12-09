"""LMS tools.

The signed-in member id comes from the request, not from model arguments.
Leave services keep their own ownership and approver checks. Submission,
cancellation, approval, and rejection prepare a confirmation and do not
write during the proposal.
"""

from datetime import date, datetime, timezone
from typing import Literal, Optional
from uuid import UUID
from utils.decimal_formatting import format_quantity

from fastapi import HTTPException
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError

import security
from services.ai.confirmation import propose_confirmation, require_conversation_id
from services.ai.errors import rollback_session, tool_result
from services.ai.leave.approval_actions import record_manager_leave_approvals
from services.ai.leave.team_actions import record_team_balances, record_team_members
from services.ai.leave.hr_report_actions import record_hr_leave_requests
from services.ai.leave.mutations import (
    APPROVE_ASSIGNED_LEAVE,
    APPROVE_HR_LEAVE,
    CANCEL_OWN_LEAVE,
    REJECT_ASSIGNED_LEAVE,
    REJECT_HR_LEAVE,
    SUBMIT_LEAVE_REQUEST,
    SUBMIT_LEAVE_FOR_REPORT,
    CANCEL_REPORT_LEAVE,
)
from services.leave.team_service import list_direct_reports, list_team, require_direct_report
from services.workspace import direct_report_count
from services.leave.balance_service import list_balances
from services.leave.encashment_service import (
    POLICY_NOTE as ENCASHMENT_POLICY_NOTE,
    employee_encashment,
    own_encashment,
    pending_encashments,
)
from services.leave.policy_sync_service import synchronize_master_leave_policy
from services.leave.decision_service import list_approvals
from services.leave.employment_service import read_own_employment
from services.leave.identity import EmployeeNotFound, resolve_active_employee
from services.ai.leave.precheck import already_decided, precheck_leave_change
from services.notifications import list_notifications
from services.notifications.inbox import MODULE_LMS
from services.ai.leave.policy_qa import (
    available_policy_documents,
    policy_content_result,
    policy_open_result,
)
from services.leave.policy_service import list_current_holidays
from services.leave.report_service import balance_report, request_report_with_identity
from services.leave.request_service import get_own_request, list_own_requests


class EmptyArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposeLeaveArguments(BaseModel):
    """The leave request to confirm. The member id is not accepted."""

    model_config = ConfigDict(extra="forbid")

    type_code: Literal["EL"] = "EL"
    start_date: date
    end_date: date
    # A full day unless the user asks for a morning (first_half) or afternoon (second_half).
    portion: Literal["full", "first_half", "second_half"] = "full"
    # No max_length here: an over-long reason must reach the leave service's
    # check so the user is told the limit, instead of the model shortening it.
    reason: Optional[str] = Field(
        default=None,
        description="The user's reason exactly as they wrote it. Never shorten, summarise or rewrite it.",
    )


class ProposeCancellationArguments(BaseModel):
    """Sessions of the signed-in employee's own request. The actor is not accepted."""

    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID
    session_ids: list[UUID] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=500)


class TeamYearArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leave_year: Optional[int] = Field(default=None, ge=2000, le=2100)


class ProposeLeaveForReportArguments(ProposeLeaveArguments):
    """Leave for one of the signed-in manager's direct reports.

    The manager is the signed-in member; only the report is named here.
    """

    employee_user_id: UUID
    # The name the manager used. The server checks it matches the chosen report.
    employee_name: str = Field(min_length=1, max_length=120)


class ProposeReportCancellationArguments(ProposeCancellationArguments):
    """Sessions of a direct report's request, cancelled by their manager."""


class ProposeApprovalArguments(BaseModel):
    """An approval of a request assigned to the signed-in member."""

    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID
    # Whose leave the user means. The tool refuses if the request belongs to someone else
    # (QA 07-Dec: asked to approve Diya's leave, a card for Rohan's request was prepared).
    employee_name: Optional[str] = Field(
        default=None, max_length=120, description="The employee's name as the user said it. Always pass it."
    )
    comment: Optional[str] = Field(default=None, max_length=500)
    reason: Optional[str] = Field(default=None, max_length=500)


class ProposeRejectionArguments(BaseModel):
    """A rejection of a request assigned to the signed-in member."""

    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID
    reason: str = Field(min_length=1, max_length=500)
    employee_name: Optional[str] = Field(
        default=None, max_length=120, description="The employee's name as the user said it. Always pass it."
    )
    comment: Optional[str] = Field(default=None, max_length=500)


class YearArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leave_year: Optional[int] = Field(default=None, ge=1, le=9999)


def normalise_request_status(value):
    """Accept the status the way people (and the model) write it (QA #17).

    'Pending', ' PENDING ' and 'canceled' become the stored values; 'all' or
    'any' means no filter. Anything else is passed on for the service to refuse.
    """
    if not isinstance(value, str):
        return value
    cleaned = value.strip().lower()
    if cleaned in ("", "all", "any"):
        return None
    return {"canceled": "cancelled"}.get(cleaned, cleaned)


class RequestListArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leave_year: Optional[int] = Field(default=None, ge=1, le=9999)
    status: Optional[str] = None

    _status = field_validator("status", mode="before")(normalise_request_status)


class RequestArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leave_request_code: UUID


class ApprovalArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Optional[str] = None

    _status = field_validator("status", mode="before")(normalise_request_status)


class HolidayYearArguments(BaseModel):
    """One calendar year. The signed-in HR Admin is not accepted here."""

    model_config = ConfigDict(extra="forbid")

    year: int = Field(ge=1, le=9999)


class PendingEncashmentArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_settled: bool = Field(
        default=False, description="Also list employees whose pending encashment was already marked as encashed"
    )


class EmployeeEncashmentArguments(BaseModel):
    """One employee, by the job_code from find_employee. Names come from the database."""

    model_config = ConfigDict(extra="forbid")

    job_code: UUID


# Earned Leave rules under the HR policy effective 1 September 2026, returned with encashment
# reads so the assistant explains them from backend data rather than memory.
EL_POLICY_FACTS = {
    "annual_entitlement_days": "24",
    "monthly_credit_days": "2",
    "first_and_last_month": "Pro rata: 2 x days employed in the month / days in the month",
    "maximum_balance_days": "60",
    "above_maximum": "Days above 60 are pending encashment; monthly credits stop at 60 and resume below it",
    "expiry": "Earned Leave does not expire; unused days carry into the next year",
    "encashment": ENCASHMENT_POLICY_NOTE,
    "nucleus_role": "Nucleus tracks pending encashment and records when HR marks it encashed; it does not "
                    "calculate or make payments",
}


def _encashment_view(summary, *, history: bool = True) -> dict:
    view = {
        "employee_name": summary.employee_name,
        "employee_code": summary.employee_code,
        "el_position": format_quantity(summary.position),
        "available": format_quantity(summary.available),
        "held_by_pending_requests": format_quantity(summary.reserved),
        "maximum_balance": format_quantity(summary.maximum),
        "pending_encashment": format_quantity(summary.pending_encashment),
        "encashed_so_far": format_quantity(summary.encashed_total),
    }
    if history:
        view["encashment_history"] = [
            {
                "encashed": format_quantity(item.quantity),
                "pending_before": format_quantity(item.pending_before),
                "pending_after": format_quantity(item.pending_after),
                "marked_by": item.actor_name,
                "marked_on": item.created_at.date().isoformat() if item.created_at else None,
            }
            for item in summary.history
        ]
    return view


class HrBalanceArguments(BaseModel):
    """One leave year. Employee identity is not accepted from the model."""

    model_config = ConfigDict(extra="forbid")

    leave_year: int = Field(ge=2000, le=9999)


class HrRequestArguments(BaseModel):
    """Optional leave year (defaults to the current year) and request status."""

    model_config = ConfigDict(extra="forbid")

    leave_year: Optional[int] = Field(default=None, ge=2000, le=9999)
    status: Optional[Literal["pending", "approved", "rejected", "cancelled"]] = None

    _status = field_validator("status", mode="before")(normalise_request_status)


class PolicyDocumentArguments(BaseModel):
    """One policy file. Actor identity is not accepted."""

    model_config = ConfigDict(extra="forbid")

    file_id: Optional[str] = Field(default=None, min_length=1, max_length=200)


class PolicyContentArguments(BaseModel):
    """Policy content for a question. Actor identity is not accepted."""

    model_config = ConfigDict(extra="forbid")

    file_id: Optional[str] = Field(default=None, min_length=1, max_length=200)
    question: Optional[str] = Field(default=None, min_length=1, max_length=500)


LEAVE_UNAVAILABLE = "The leave information could not be read."
POLICY_UNAVAILABLE = "The policy document could not be read."
NOTIFICATION_LIMIT = 20
OWN_RESULT_LIMIT = 100
REPORT_LIMIT = 100
_EARNED_LEAVE = "EL"
_BALANCE_QUANTITIES = (
    "entitled_quantity",
    "accrued_quantity",
    "credited_quantity",
    "carried_in_quantity",
    "reserved_quantity",
    "used_quantity",
    "expired_quantity",
    "transferred_quantity",
    "written_off_quantity",
    "available_quantity",
)


def _policy_documents_allowed(db, member_id: UUID) -> bool:
    """Register the policy list only for a caller the service would accept.

    ``EmployeeNotFound`` is an authorization result and leaves the transaction
    usable. Any other failure, including a database error, rolls the session
    back and omits the tool.
    """
    try:
        resolve_active_employee(db, member_id)
    except EmployeeNotFound:
        try:
            return security.is_hr_admin(db, member_id) is True
        except Exception:
            rollback_session(db)
            return False
    except Exception:
        rollback_session(db)
        return False
    return True


def _notification_view(record) -> dict:
    return {
        "title": record.title,
        "body": record.body,
        "created_at": record.created_at,
        "read_at": record.read_at,
    }


def _hr_reports_allowed(current_user: dict, db) -> bool:
    """Register the HR reports only for an active access-level 5 user."""
    try:
        security.require_roles(current_user, db, (security.HR_ADMIN,))
    except HTTPException:
        return False
    except Exception:
        rollback_session(db)
        return False
    return True


def _holiday_view(record) -> dict:
    return {
        "holiday_name": record.holiday_name,
        "holiday_date": record.holiday_date,
    }


def _balance_view(row) -> dict:
    view = {
        "job_code": row.job_code,
        "employee_name": row.employee_name,
        "type_code": row.type_code,
        "display_name": row.display_name,
        "leave_year": row.leave_year,
    }
    for name in _BALANCE_QUANTITIES:
        value = getattr(row, name)
        view[name] = None if value is None else format_quantity(value)
    return view


def _request_view(row) -> dict:
    return {
        "leave_request_code": row.leave_request_code,
        "job_code": row.job_code,
        "type_code": row.type_code,
        "leave_year": row.leave_year,
        "status": row.status,
        "start_date": row.start_date,
        "end_date": row.end_date,
        "total_quantity": format_quantity(row.total_quantity),
        "routed_to": row.routed_to,
        "assigned_approver_user_id": row.assigned_approver_user_id,
        "submitted_by_user_id": row.submitted_by_user_id,
        "submitted_at": row.submitted_at,
        "is_hr_exception": row.is_hr_exception,
    }


def _hr_request_view(row) -> dict:
    """Expose only safe fields needed by the HR leave report."""
    request = row.request
    return {
        "leave_request_code": request.leave_request_code,
        "employee_name": row.employee_name,
        "employee_code": row.employee_code,
        "type_code": request.type_code,
        "start_date": request.start_date,
        "end_date": request.end_date,
        "total_quantity": format_quantity(request.total_quantity),
        "status": request.status,
        "routed_to": request.routed_to,
        "is_hr_exception": request.is_hr_exception,
        "reason": request.reason,
    }

def _bounded(rows, project) -> dict:
    """Keep the service result intact and expose at most the report limit.

    The service still returns its full query. This slice keeps that order and
    does not change the service.
    """
    visible = [project(row) for row in list(rows)[:REPORT_LIMIT]]
    return {"rows": visible, "truncated": len(rows) > REPORT_LIMIT}


def _allow(row, names: tuple[str, ...]) -> dict:
    """Copy only the named fields. Every name is required.

    A missing mapping key or attribute fails the read. Extra mapping keys and
    attributes are dropped.
    """
    if isinstance(row, dict):
        return {name: row[name] for name in names}
    return {name: getattr(row, name) for name in names}


def _recent(rows, project, limit: int) -> dict:
    """Keep the newest ``limit`` rows without reversing the service order.

    ``list_own_requests`` and ``list_approvals`` return the oldest start date
    first. The newest rows are the tail of that sequence, and they stay in
    that order. ``truncated`` is true only when older rows were omitted.
    """
    selected = list(rows)
    visible = selected[max(len(selected) - limit, 0):]
    return {
        "rows": [project(row) for row in visible],
        "truncated": len(selected) > limit,
    }


_BALANCE_FIELDS = (
    "leave_balance_id",
    "job_code",
    "leave_type_id",
    "type_code",
    "display_name",
    "leave_year",
    *_BALANCE_QUANTITIES,
)
_BUCKET_FIELDS = (
    "leave_balance_bucket_id",
    "source",
    "credit_date",
    "source_credit_date",
    "original_quantity",
    "reserved_quantity",
    "used_quantity",
    "expired_quantity",
    "transferred_quantity",
    "written_off_quantity",
    "available_quantity",
)
_SESSION_FIELDS = (
    "leave_request_day_id",
    "leave_date",
    "session",
    "quantity",
    "blocks_calendar",
)
_REQUEST_FIELDS = (
    "leave_request_code",
    "job_code",
    "type_code",
    "leave_year",
    "status",
    "routed_to",
    "assigned_approver_user_id",
    "submitted_by_user_id",
    "start_date",
    "end_date",
    "total_quantity",
    "submitted_at",
)
_ACTION_FIELDS = (
    "leave_request_action_id",
    "action_type",
    "actor_user_id",
    "actor_kind",
    "comment",
    "reason",
    "created_at",
)
_CANCELLATION_SESSION_FIELDS = (
    "leave_cancellation_day_id",
    "leave_request_day_id",
    "leave_date",
    "session",
    "quantity",
)
_CANCELLATION_FIELDS = (
    "leave_cancellation_id",
    "requested_by_user_id",
    "actor_kind",
    "reason",
    "is_after_start",
    "created_at",
)
_EMPLOYMENT_FIELDS = (
    "job_code",
    "date_of_joining",
    "last_working_date",
    "reporting_manager_user_id",
    "active",
    "user_status",
)


def _nested(row, name: str):
    """Return a required nested collection. A missing name fails the read."""
    if isinstance(row, dict):
        return row[name]
    return getattr(row, name)


def _balance_snapshot(row) -> dict:
    view = _allow(row, _BALANCE_FIELDS)
    view["buckets"] = [_allow(bucket, _BUCKET_FIELDS) for bucket in _nested(row, "buckets")]
    return view


def _request_history(row) -> dict:
    view = _allow(row, _REQUEST_FIELDS)
    view["sessions"] = [_allow(session, _SESSION_FIELDS) for session in _nested(row, "sessions")]
    return view


def _request_detail(row) -> dict:
    view = _allow(
        row,
        _REQUEST_FIELDS + (
            "reason",
            "is_retroactive",
            "is_hr_exception",
            "hr_exception_reason",
            "decided_at",
        ),
    )
    view["sessions"] = [_allow(session, _SESSION_FIELDS) for session in _nested(row, "sessions")]
    view["actions"] = [_allow(action, _ACTION_FIELDS) for action in _nested(row, "actions")]
    view["cancellations"] = [
        {
            **_allow(cancellation, _CANCELLATION_FIELDS),
            "sessions": [
                _allow(session, _CANCELLATION_SESSION_FIELDS)
                for session in _nested(cancellation, "sessions")
            ],
        }
        for cancellation in _nested(row, "cancellations")
    ]
    return view


def _approval_item(row) -> dict:
    view = _allow(
        row,
        (
            "leave_request_code",
            "job_code",
            "type_code",
            "leave_year",
            "status",
            "routed_to",
            "assigned_approver_user_id",
            "start_date",
            "end_date",
            "total_quantity",
            "submitted_at",
        ),
    )
    # Who asked and why (QA #15/#16); absent on older service objects.
    view["employee_name"] = getattr(row, "employee_name", None) if not isinstance(row, dict) else row.get("employee_name")
    view["reason"] = getattr(row, "reason", None) if not isinstance(row, dict) else row.get("reason")
    view["sessions"] = [_allow(session, _SESSION_FIELDS) for session in _nested(row, "sessions")]
    return view


def _leave_days_check(db, start_date: date, end_date: date, portion: str) -> dict | None:
    """Check a proposed range against the real leave calendar before showing a Confirm card.

    Returns None when the range has working days, or an error the model can
    relay (weekends and company holidays named by date). The leave service
    applies the same rules again when the request is confirmed.
    """
    from services.leave.calendar import CalendarRuleError, expand_sessions
    from services.leave.request_service import _current_holidays, _policy_on

    if end_date < start_date:
        return {"error": "The end date is before the start date."}
    try:
        policy = _policy_on(db, start_date)
        holidays = _current_holidays(db)
        sessions = expand_sessions(
            start_date,
            end_date,
            portion=portion,
            holidays=holidays,
            saturday_is_weekend=policy.saturday_is_weekend,
            sunday_is_weekend=policy.sunday_is_weekend,
        )
    except CalendarRuleError as exc:
        skipped = []
        day = start_date
        while day <= end_date and len(skipped) < 10:
            reason = "a company holiday" if day in set(holidays) else f"a {day:%A}, a non-working day"
            skipped.append(f"{day.isoformat()} is {reason}")
            day = date.fromordinal(day.toordinal() + 1)
        return {"error": "No working days to take leave on: " + "; ".join(skipped) + ".", "detail": str(exc)}
    except Exception:
        return None  # the service re-checks on confirm
    return {
        "working_days": sorted({s.leave_date.isoformat() for s in sessions}),
        "days": float(sum(s.quantity for s in sessions)),
    }


NOT_YOUR_DECISION = {
    "error": "That leave request isn't waiting for your decision. No change was prepared.",
    "refused": True,
}


def _decision_target(db, leave_request_code, may_decide):
    """The request and its owner, only if the caller may decide it; else None.

    Runs before anything about the request is revealed: an unknown code and a
    request the caller may not decide get the same generic refusal.
    """
    try:
        from models.employeeDetails import nc_EmployeeDetails
        from models.leave_request import nc_leave_request

        request = db.get(nc_leave_request, leave_request_code)
        if request is None or not may_decide(request):
            return None
        return request, db.get(nc_EmployeeDetails, request.job_code)
    except Exception:  # noqa: BLE001 - fail closed; the confirm step re-checks everything
        rollback_session(db)
        return None


def _decision_preview(request, owner) -> dict:
    """What the Confirm card shows, read from the database (never the model's words)."""
    start, end = request.start_date, request.end_date
    return {
        "employee": (owner.full_name or owner.first_name) if owner is not None else None,
        "employee_code": owner.employee_code if owner is not None else None,
        "leave_type": request.type_code,
        "start_date": start.isoformat() if start else None,
        "end_date": end.isoformat() if end and end != start else None,
        "days": format_quantity(request.total_quantity) if request.total_quantity is not None else None,
    }


def _wrong_person(db, leave_request_code, employee_name) -> dict | None:
    """Refuse when the named person is not the owner of this leave request.

    Call only after _decision_target confirmed the caller may decide this request.
    """
    if not employee_name or not str(employee_name).strip():
        return None
    try:
        from models.employeeDetails import nc_EmployeeDetails
        from models.leave_request import nc_leave_request

        request = db.get(nc_leave_request, leave_request_code)
        owner = db.get(nc_EmployeeDetails, request.job_code) if request is not None else None
    except Exception:  # noqa: BLE001 - the confirm step re-checks ownership of the decision
        return None
    if owner is None or _same_person(employee_name, owner):
        return None
    actual = owner.full_name or owner.first_name or "another employee"
    return {
        "error": (
            f"That leave request belongs to {actual}, not {employee_name}. No change was prepared. "
            f"Check {employee_name}'s requests and try again."
        ),
        "refused": True,
    }


def _same_person(spoken_name: str, employee) -> bool:
    """Whether the name the manager used refers to this employee (first, last or full name)."""
    from services.ai.identity_check import names_match

    return names_match(spoken_name, employee)


def _has_direct_reports(db, member_id: UUID) -> bool:
    """Whether to bind the team tools. Fails closed: no team tools on any error.

    The team service re-checks the direct-report relationship on every call.
    """
    try:
        return direct_report_count(db, member_id) > 0
    except SQLAlchemyError:
        rollback_session(db)
        return False
    except Exception:
        return False


def leave_tools(current_user: dict, db) -> list:
    """Return own-leave and own-approval reads."""
    member_id = UUID(str(current_user["member_id"]))

    @tool("list_leave_balances", args_schema=YearArguments)
    def list_leave_balances(leave_year: Optional[int] = None) -> str:
        """Read the signed-in employee's leave balances."""

        def _read():
            employee = resolve_active_employee(db, member_id)
            year = datetime.now(timezone.utc).year if leave_year is None else leave_year
            return [
                _balance_snapshot(row)
                for row in list_balances(db, job_code=employee.job_code, leave_year=year)
            ]

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    @tool("list_leave_requests", args_schema=RequestListArguments)
    def list_leave_requests(
        leave_year: Optional[int] = None,
        status: Optional[str] = None,
    ) -> str:
        """Read the signed-in employee's leave requests.

        At most the newest 100 requests are returned. They stay in the
        service order, oldest start date first within that window. The result
        has ``rows`` and ``truncated``. ``truncated`` is true when older
        requests were omitted.
        """

        def _read():
            return _recent(
                list_own_requests(
                    db,
                    member_id=member_id,
                    leave_year=leave_year,
                    status=status,
                ),
                _request_history,
                OWN_RESULT_LIMIT,
            )

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    @tool("get_leave_request", args_schema=RequestArguments)
    def get_leave_request(leave_request_code: UUID) -> str:
        """Read one leave request owned by the signed-in employee."""

        def _read():
            return _request_detail(get_own_request(
                db,
                member_id=member_id,
                leave_request_code=leave_request_code,
            ))

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    @tool("read_employment_facts", args_schema=EmptyArguments)
    def read_employment_facts() -> str:
        """Read the signed-in employee's joining date and reporting manager."""

        def _read():
            return _allow(read_own_employment(db, member_id), _EMPLOYMENT_FIELDS)

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    @tool("list_leave_approvals", args_schema=ApprovalArguments)
    def list_leave_approvals(status: Optional[str] = None) -> str:
        """Read leave requests assigned to the signed-in approver.

        At most the newest 100 approvals are returned. They stay in the
        service order, oldest start date first within that window. The result
        has ``rows`` and ``truncated``. ``truncated`` is true when older
        approvals were omitted.
        """

        def _read():
            result = _recent(
                list_approvals(db, actor_user_id=member_id, status=status),
                _approval_item,
                OWN_RESULT_LIMIT,
            )
            # The chat draws the same approval cards however the question was worded (QA #16).
            record_manager_leave_approvals(result)
            return result

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    @tool("list_leave_notifications", args_schema=EmptyArguments)
    def list_leave_notifications() -> str:
        """Read the latest leave notifications for the signed-in user."""

        def _read():
            # Query filters to LMS at the service layer so payroll and
            # employee_details rows never enter this leave-specific tool.
            # Ownership is checked again, then the newest rows are kept.
            page = list_notifications(
                db,
                user_id=member_id,
                module=MODULE_LMS,
                limit=NOTIFICATION_LIMIT,
            )
            owned = [
                row for row in page.notifications
                if str(row.recipient_user_id) == str(member_id)
            ]
            return [_notification_view(row) for row in owned]

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    @tool("propose_leave_request", args_schema=ProposeLeaveArguments)
    def propose_leave_request(
        start_date: date,
        end_date: date,
        type_code: str = "EL",
        portion: str = "full",
        reason: Optional[str] = None,
    ) -> str:
        """Prepare the signed-in employee's leave request. This does not submit it.

        Weekends and company holidays are checked here; do not judge them yourself.
        """

        def _propose():
            days = _leave_days_check(db, start_date, end_date, portion)
            if days and "error" in days:
                return days
            from services.leave.request_service import submit_request

            try:
                job_code = resolve_active_employee(db, member_id).job_code
            except Exception:  # noqa: BLE001 - only used to describe an overlap
                job_code = None
            refused = precheck_leave_change(
                db,
                lambda: submit_request(
                    db, member_id=member_id, type_code=type_code, start_date=start_date,
                    end_date=end_date, portion=portion, reason=reason,
                ),
                start_date=start_date, end_date=end_date, job_code=job_code,
            )
            if refused:
                return refused
            arguments = {
                "type_code": type_code,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "portion": portion,
                "reason": reason,
            }
            preview = {"action": SUBMIT_LEAVE_REQUEST, **arguments}
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=SUBMIT_LEAVE_REQUEST,
                arguments=arguments,
                preview=preview,
            )
            return {"confirmation_required": True, "preview": preview, **(days or {})}

        return tool_result(db, _propose, "The leave request could not be prepared.")

    @tool("propose_leave_cancellation", args_schema=ProposeCancellationArguments)
    def propose_leave_cancellation(
        leave_request_code: UUID,
        session_ids: list[UUID],
        reason: str,
    ) -> str:
        """Prepare cancellation of the signed-in employee's own leave. This does not cancel it."""

        def _propose():
            from services.leave.request_service import cancel_request

            refused = precheck_leave_change(
                db,
                lambda: cancel_request(
                    db, leave_request_code=leave_request_code, actor_user_id=member_id,
                    session_ids=list(session_ids), reason=reason,
                ),
            )
            if refused:
                return refused
            arguments = {
                "leave_request_code": str(leave_request_code),
                "session_ids": [str(item) for item in session_ids],
                "reason": reason,
            }
            preview = {"action": CANCEL_OWN_LEAVE, **arguments}
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=CANCEL_OWN_LEAVE,
                arguments=arguments,
                preview=preview,
            )
            return {"confirmation_required": True, "preview": preview}

        return tool_result(db, _propose, "The leave cancellation could not be prepared.")

    @tool("propose_leave_approval", args_schema=ProposeApprovalArguments)
    def propose_leave_approval(
        leave_request_code: UUID,
        employee_name: Optional[str] = None,
        comment: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> str:
        """Prepare approval of a request assigned to the signed-in member. This does not approve it."""

        def _propose():
            target = _decision_target(
                db, leave_request_code,
                lambda request: str(request.assigned_approver_user_id) == str(member_id),
            )
            if target is None:
                return NOT_YOUR_DECISION
            wrong = _wrong_person(db, leave_request_code, employee_name)
            if wrong:
                return wrong
            decided = already_decided(db, leave_request_code, member_id=member_id)
            if decided:
                return decided
            arguments = {
                "leave_request_code": str(leave_request_code),
                "decision": "approve",
                "comment": comment,
                "reason": reason,
            }
            preview = {"action": APPROVE_ASSIGNED_LEAVE, **arguments, **_decision_preview(*target)}
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=APPROVE_ASSIGNED_LEAVE,
                arguments=arguments,
                preview=preview,
            )
            return {"confirmation_required": True, "preview": preview}

        return tool_result(db, _propose, "The leave approval could not be prepared.")

    @tool("propose_leave_rejection", args_schema=ProposeRejectionArguments)
    def propose_leave_rejection(
        leave_request_code: UUID,
        reason: str,
        employee_name: Optional[str] = None,
        comment: Optional[str] = None,
    ) -> str:
        """Prepare rejection of a request assigned to the signed-in member. This does not reject it."""

        def _propose():
            target = _decision_target(
                db, leave_request_code,
                lambda request: str(request.assigned_approver_user_id) == str(member_id),
            )
            if target is None:
                return NOT_YOUR_DECISION
            wrong = _wrong_person(db, leave_request_code, employee_name)
            if wrong:
                return wrong
            decided = already_decided(db, leave_request_code, member_id=member_id)
            if decided:
                return decided
            arguments = {
                "leave_request_code": str(leave_request_code),
                "decision": "reject",
                "comment": comment,
                "reason": reason,
            }
            preview = {"action": REJECT_ASSIGNED_LEAVE, **arguments, **_decision_preview(*target)}
            propose_confirmation(
                member_id=member_id,
                conversation_id=require_conversation_id(),
                tool_name=REJECT_ASSIGNED_LEAVE,
                arguments=arguments,
                preview=preview,
            )
            return {"confirmation_required": True, "preview": preview}

        return tool_result(db, _propose, "The leave rejection could not be prepared.")

    @tool("read_my_leave_encashment", args_schema=EmptyArguments)
    def read_my_leave_encashment() -> str:
        """Read the signed-in employee's Earned Leave position, the 60-day maximum, pending
        encashment (days above 60) and encashment history, plus the EL accrual rules."""

        def _read():
            employee = resolve_active_employee(db, member_id)
            return {**_encashment_view(own_encashment(db, employee.job_code)), "policy": EL_POLICY_FACTS}

        return tool_result(db, _read, LEAVE_UNAVAILABLE)

    tools = [
        list_leave_balances,
        read_my_leave_encashment,
        list_leave_requests,
        get_leave_request,
        read_employment_facts,
        list_leave_approvals,
        list_leave_notifications,
        propose_leave_request,
        propose_leave_cancellation,
        propose_leave_approval,
        propose_leave_rejection,
    ]
    if _policy_documents_allowed(db, member_id):
        @tool("list_leave_policy_documents", args_schema=EmptyArguments)
        def list_leave_policy_documents() -> str:
            """List leave policy document names and ids. Does not download file contents."""

            def _read():
                return available_policy_documents(db, member_id)

            return tool_result(db, _read, POLICY_UNAVAILABLE)

        @tool("read_leave_policy_content", args_schema=PolicyContentArguments)
        def read_leave_policy_content(
            file_id: Optional[str] = None,
            question: Optional[str] = None,
        ) -> str:
            """Read the HR/leave policy text needed to answer a policy question.

            Returns extracted passages with page or section references (including
            table-N sections when layout-aware extraction succeeds). Follow the
            returned guidance: state numeric entitlements only when a leave type
            and value are clearly paired; if structure_uncertain is true or a
            table is ambiguous, abstain and point the user to
            open_leave_policy_document. The text explains policy only; leave
            balances and entitlements still come from leave services.
            """

            def _read():
                return policy_content_result(
                    db,
                    member_id,
                    file_id=file_id,
                    question=question,
                )

            return tool_result(db, _read, POLICY_UNAVAILABLE)

        @tool("open_leave_policy_document", args_schema=PolicyDocumentArguments)
        def open_leave_policy_document(file_id: Optional[str] = None) -> str:
            """Return authenticated Nucleus view and download paths for the original policy file."""

            def _read():
                return policy_open_result(db, member_id, file_id=file_id)

            return tool_result(db, _read, POLICY_UNAVAILABLE)

        tools.extend([
            list_leave_policy_documents,
            read_leave_policy_content,
            open_leave_policy_document,
        ])
    if _hr_reports_allowed(current_user, db):
        @tool("list_company_holidays", args_schema=HolidayYearArguments)
        def list_company_holidays(year: int) -> str:
            """List current company holiday names and dates for one year."""

            def _read():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                rows = list_current_holidays(db, actor_user_id=member_id, year=year)
                return [_holiday_view(row) for row in rows]

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("list_hr_leave_balances", args_schema=HrBalanceArguments)
        def list_hr_leave_balances(leave_year: int) -> str:
            """List Earned Leave balances for one year. At most 100 rows are returned."""

            def _read():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                rows = balance_report(
                    db,
                    actor_user_id=member_id,
                    leave_year=leave_year,
                    type_code=_EARNED_LEAVE,
                )
                return _bounded(rows, _balance_view)

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("list_hr_leave_requests", args_schema=HrRequestArguments)
        def list_hr_leave_requests(
            leave_year: Optional[int] = None,
            status: Optional[str] = None,
        ) -> str:
            """List leave requests for one year; defaults to the current year."""

            def _read():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                report_year = (
                    datetime.now(timezone.utc).year
                    if leave_year is None
                    else leave_year
                )
                rows = request_report_with_identity(
                    db,
                    actor_user_id=member_id,
                    leave_year=report_year,
                    status=status,
                )
                result = _bounded(rows, _hr_request_view)
                record_hr_leave_requests(result)

                # Keep the employee's reason out of the LLM-facing tool result.
                return {
                    "rows": [
                        {key: value for key, value in row.items() if key != "reason"}
                        for row in result["rows"]
                    ],
                    "truncated": result["truncated"],
                }

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("propose_hr_leave_approval", args_schema=ProposeApprovalArguments)
        def propose_hr_leave_approval(
            leave_request_code: UUID,
            employee_name: Optional[str] = None,
            comment: Optional[str] = None,
            reason: Optional[str] = None,
        ) -> str:
            """Prepare approval of a leave request routed to HR. HR cannot approve manager-routed requests. An HR Admin may approve their own request only as a final fallback when they have no reporting manager and no other active HR Admin exists; a reason is mandatory for this exceptional self-approval. This only asks for confirmation; it does not approve the request."""
            def _propose():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                target = _decision_target(db, leave_request_code, lambda request: request.routed_to == "hr")
                if target is None:
                    return NOT_YOUR_DECISION
                wrong = _wrong_person(db, leave_request_code, employee_name)
                if wrong:
                    return wrong
                decided = already_decided(db, leave_request_code, hr=True)
                if decided:
                    return decided
                arguments = {
                    "leave_request_code": str(leave_request_code),
                    "decision": "approve",
                    "comment": comment,
                    "reason": reason,
                }
                preview = {"action": APPROVE_HR_LEAVE, **arguments, **_decision_preview(*target)}
                propose_confirmation(
                    member_id=member_id,
                    conversation_id=require_conversation_id(),
                    tool_name=APPROVE_HR_LEAVE,
                    arguments=arguments,
                    preview=preview,
                )
                return {"confirmation_required": True, "preview": preview}

            return tool_result(db, _propose, "The HR leave approval could not be prepared.")

        @tool("propose_hr_leave_rejection", args_schema=ProposeRejectionArguments)
        def propose_hr_leave_rejection(
            leave_request_code: UUID,
            reason: str,
            employee_name: Optional[str] = None,
            comment: Optional[str] = None,
        ) -> str:
            """Prepare rejection of a leave request routed to HR. HR cannot reject manager-routed requests or their own leave request. This only asks for confirmation; it does not reject the request."""
            def _propose():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                target = _decision_target(db, leave_request_code, lambda request: request.routed_to == "hr")
                if target is None:
                    return NOT_YOUR_DECISION
                wrong = _wrong_person(db, leave_request_code, employee_name)
                if wrong:
                    return wrong
                decided = already_decided(db, leave_request_code, hr=True)
                if decided:
                    return decided
                arguments = {
                    "leave_request_code": str(leave_request_code),
                    "decision": "reject",
                    "comment": comment,
                    "reason": reason,
                }
                preview = {"action": REJECT_HR_LEAVE, **arguments, **_decision_preview(*target)}
                propose_confirmation(
                    member_id=member_id,
                    conversation_id=require_conversation_id(),
                    tool_name=REJECT_HR_LEAVE,
                    arguments=arguments,
                    preview=preview,
                )
                return {"confirmation_required": True, "preview": preview}

            return tool_result(db, _propose, "The HR leave rejection could not be prepared.")
        @tool("sync_leave_policy_document", args_schema=EmptyArguments)
        def sync_leave_policy_document() -> str:
            """Manually synchronize the single master leave policy document from the configured Google Drive folder. HR Admin only. Use only when the HR Admin explicitly requests a policy synchronization."""

            def _sync():
                security.require_roles(
                    current_user,
                    db,
                    (security.HR_ADMIN,),
                )
                return synchronize_master_leave_policy(
                    db,
                    actor_user_id=member_id,
                )

            return tool_result(
                db,
                _sync,
                "The leave policy synchronization could not be completed.",
            )
        @tool("list_pending_leave_encashments", args_schema=PendingEncashmentArguments)
        def list_pending_leave_encashments(include_settled: bool = False) -> str:
            """List employees with Earned Leave above the 60-day maximum (pending encashment). HR Admin only."""

            def _read():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                rows = pending_encashments(db, actor_user_id=member_id, include_settled=include_settled)
                return {**_bounded(rows, lambda row: _encashment_view(row, history=False)),
                        "policy": EL_POLICY_FACTS}

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("read_employee_leave_encashment", args_schema=EmployeeEncashmentArguments)
        def read_employee_leave_encashment(job_code: UUID) -> str:
            """Read one employee's EL position, pending encashment and encashment history. HR Admin only."""

            def _read():
                security.require_roles(current_user, db, (security.HR_ADMIN,))
                summary = employee_encashment(db, actor_user_id=member_id, job_code=job_code)
                return {**_encashment_view(summary), "policy": EL_POLICY_FACTS}

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        tools.extend([
            list_pending_leave_encashments,
            read_employee_leave_encashment,
            list_company_holidays,
            list_hr_leave_balances,
            list_hr_leave_requests,
            propose_hr_leave_approval,
            propose_hr_leave_rejection,
            sync_leave_policy_document,
        ])
    if _has_direct_reports(db, member_id):
        @tool("list_my_team", args_schema=EmptyArguments)
        def list_my_team() -> str:
            """List who reports to the signed-in manager: name, job title, work email, employee code,
            joining date. No leave data. Use for 'who works under me', 'my team', 'my direct reports'.
            The chat shows these as cards, so reply in one short sentence."""

            def _read():
                members = list_direct_reports(db, manager_user_id=member_id)
                result = {"members": members, "count": len(members)}
                record_team_members(result)
                return result

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("list_team_balances", args_schema=TeamYearArguments)
        def list_team_balances(leave_year: Optional[int] = None) -> str:
            """Leave balances of every direct report for one year, in one consistent layout: per leave
            type the entitled, accrued, used, pending and available days. Use for 'team leave balances',
            'how much leave does my team have'. The chat shows a table, so reply in one short sentence."""

            def _read():
                year = leave_year or datetime.now(timezone.utc).year
                members = []
                for member in list_team(db, manager_user_id=member_id, leave_year=year):
                    members.append({
                        "user_id": str(member.user_id),
                        "name": member.name,
                        "balances": [
                            {
                                "type_code": row.type_code,
                                "display_name": row.display_name,
                                "entitled_quantity": format_quantity(row.entitled_quantity),
                                "accrued_quantity": format_quantity(row.accrued_quantity),
                                "used_quantity": format_quantity(row.used_quantity),
                                "pending_quantity": format_quantity(row.reserved_quantity),
                                "available_quantity": format_quantity(row.available_quantity),
                            }
                            for row in member.balances
                        ],
                    })
                members.sort(key=lambda m: (m["name"] or "").lower())
                result = {"leave_year": year, "members": members}
                record_team_balances(result)
                return result

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("list_team_leave", args_schema=TeamYearArguments)
        def list_team_leave(leave_year: Optional[int] = None) -> str:
            """Read each direct report's leave balances and requests (manager only).

            Use the returned employee_user_id with the team leave proposal tools.
            """

            def _read():
                return [
                    {
                        "employee_user_id": str(member.user_id),
                        "name": member.name,
                        "balances": [_balance_snapshot(row) for row in member.balances],
                        "requests": [_request_history(row) for row in member.requests],
                    }
                    for member in list_team(db, manager_user_id=member_id, leave_year=leave_year)
                ]

            return tool_result(db, _read, LEAVE_UNAVAILABLE)

        @tool("propose_leave_for_report", args_schema=ProposeLeaveForReportArguments)
        def propose_leave_for_report(
            employee_user_id: UUID,
            employee_name: str,
            start_date: date,
            end_date: date,
            type_code: str = "EL",
            portion: str = "full",
            reason: Optional[str] = None,
        ) -> str:
            """Prepare leave for one of the manager's direct reports. It is approved when confirmed.

            Pass the employee_user_id from list_team_leave and the name the manager used.
            This does not apply the leave; the manager confirms it with the Confirm button.
            """

            def _propose():
                employee = require_direct_report(
                    db, manager_user_id=member_id, employee_user_id=employee_user_id
                )
                if not _same_person(employee_name, employee):
                    return {
                        "error": (
                            f"{employee_name} is not one of your direct reports. "
                            "You can only apply leave for people who report to you."
                        )
                    }
                days = _leave_days_check(db, start_date, end_date, portion)
                if days and "error" in days:
                    return days
                from services.leave.team_service import apply_for_report

                refused = precheck_leave_change(
                    db,
                    lambda: apply_for_report(
                        db, manager_user_id=member_id, employee_user_id=employee_user_id,
                        type_code=type_code, start_date=start_date, end_date=end_date,
                        portion=portion, reason=reason,
                    ),
                    start_date=start_date, end_date=end_date, job_code=employee.job_code,
                )
                if refused:
                    refused["error"] = refused["error"].replace("You already have", f"{employee.full_name or employee.first_name} already has")
                    return refused
                arguments = {
                    "employee_user_id": str(employee_user_id),
                    "type_code": type_code,
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "portion": portion,
                    "reason": reason,
                }
                preview = {
                    "action": SUBMIT_LEAVE_FOR_REPORT,
                    "employee_name": employee.full_name or employee.first_name,
                    "approved_on_confirm": True,
                    **arguments,
                }
                propose_confirmation(
                    member_id=member_id,
                    conversation_id=require_conversation_id(),
                    tool_name=SUBMIT_LEAVE_FOR_REPORT,
                    arguments=arguments,
                    preview=preview,
                )
                return {"confirmation_required": True, "preview": preview}

            return tool_result(db, _propose, "The leave for your team member could not be prepared.")

        @tool("propose_report_leave_cancellation", args_schema=ProposeReportCancellationArguments)
        def propose_report_leave_cancellation(
            leave_request_code: UUID,
            session_ids: list[UUID],
            reason: str,
        ) -> str:
            """Prepare cancellation of a direct report's leave. This does not cancel it."""

            def _propose():
                from services.leave.team_service import cancel_for_report

                refused = precheck_leave_change(
                    db,
                    lambda: cancel_for_report(
                        db, manager_user_id=member_id, leave_request_code=leave_request_code,
                        session_ids=list(session_ids), reason=reason,
                    ),
                )
                if refused:
                    return refused
                arguments = {
                    "leave_request_code": str(leave_request_code),
                    "session_ids": [str(item) for item in session_ids],
                    "reason": reason,
                }
                preview = {"action": CANCEL_REPORT_LEAVE, **arguments}
                propose_confirmation(
                    member_id=member_id,
                    conversation_id=require_conversation_id(),
                    tool_name=CANCEL_REPORT_LEAVE,
                    arguments=arguments,
                    preview=preview,
                )
                return {"confirmation_required": True, "preview": preview}

            return tool_result(db, _propose, "The cancellation could not be prepared.")

        tools.extend([list_my_team, list_team_balances, list_team_leave, propose_leave_for_report, propose_report_leave_cancellation])
    return tools
