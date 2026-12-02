"""Confirmed leave writes.

The handler runs only after a confirmation row has been claimed. It uses the
authenticated member id and the stored arguments, then calls the leave
service without committing that service's transaction.
"""

from datetime import date
import uuid
from utils.decimal_formatting import format_quantity

from services.ai.employee.mutations import EMPLOYEE_HANDLERS
from services.ai.payroll.mutations import PAYROLL_HANDLERS
from services.leave.decision_service import DecisionConflict, decide
from services.leave.request_service import cancel_request, submit_request
from services.leave.team_service import apply_for_report, cancel_for_report
import security


SUBMIT_LEAVE_REQUEST = "submit_leave_request"
CANCEL_OWN_LEAVE = "cancel_own_leave_request"
APPROVE_ASSIGNED_LEAVE = "approve_assigned_leave"
REJECT_ASSIGNED_LEAVE = "reject_assigned_leave"
APPROVE_HR_LEAVE = "approve_hr_leave"
REJECT_HR_LEAVE = "reject_hr_leave"
SUBMIT_LEAVE_FOR_REPORT = "submit_leave_for_report"
CANCEL_REPORT_LEAVE = "cancel_report_leave"


def submit_own_leave(session, member_id, arguments: dict) -> dict:
    """Recheck the active account and submit that member's own leave request."""
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        start_date = date.fromisoformat(arguments["start_date"])
        end_date = date.fromisoformat(arguments["end_date"])
        type_code = arguments["type_code"]
        portion = arguments["portion"]
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    submitted = submit_request(
        session,
        member_id=member_id,
        type_code=type_code,
        start_date=start_date,
        end_date=end_date,
        portion=portion,
        reason=arguments.get("reason"),
    )
    return _submitted_view(submitted)


def _submitted_view(submitted) -> dict:
    return {
        "leave_request_code": submitted.leave_request_code,
        "job_code": submitted.job_code,
        "type_code": submitted.type_code,
        "leave_year": submitted.leave_year,
        "status": submitted.status,
        "routed_to": submitted.routed_to,
        "assigned_approver_user_id": submitted.assigned_approver_user_id,
        "start_date": submitted.start_date,
        "end_date": submitted.end_date,
        "total_quantity": format_quantity(submitted.total_quantity),
        "is_retroactive": submitted.is_retroactive,
        "is_hr_exception": submitted.is_hr_exception,
        "sessions": [
            {
                "leave_request_day_id": item.leave_request_day_id,
                "leave_date": item.leave_date,
                "session": item.session,
                "quantity": format_quantity(item.quantity),
            }
            for item in submitted.sessions
        ],
    }


def cancel_own_leave(session, member_id, arguments: dict) -> dict:
    """Recheck the account and cancel this member's own eligible sessions."""
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        leave_request_code = _uuid(arguments, "leave_request_code")
        session_ids = _uuid_list(arguments, "session_ids")
        reason = arguments["reason"]
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    cancelled = cancel_request(
        session,
        leave_request_code=leave_request_code,
        actor_user_id=member_id,
        session_ids=session_ids,
        reason=reason,
    )
    return _cancelled_view(cancelled)


def _cancelled_view(cancelled) -> dict:
    return {
        "leave_cancellation_id": cancelled.leave_cancellation_id,
        "leave_request_code": cancelled.leave_request_code,
        "status": cancelled.status,
        "actor_kind": cancelled.actor_kind,
        "is_after_start": cancelled.is_after_start,
        "sessions": [
            {
                "leave_request_day_id": item.leave_request_day_id,
                "leave_cancellation_day_id": item.leave_cancellation_day_id,
                "leave_date": item.leave_date,
                "session": item.session,
                "quantity": format_quantity(item.quantity),
            }
            for item in cancelled.sessions
        ],
    }


def submit_leave_for_report(session, member_id, arguments: dict) -> dict:
    """Apply (and approve) leave for one of this manager's direct reports.

    ``team_service`` re-checks at execution time that the employee still
    reports to this member.
    """
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        employee_user_id = _uuid(arguments, "employee_user_id")
        start_date = date.fromisoformat(arguments["start_date"])
        end_date = date.fromisoformat(arguments["end_date"])
        type_code = arguments["type_code"]
        portion = arguments["portion"]
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    return _submitted_view(
        apply_for_report(
            session,
            manager_user_id=member_id,
            employee_user_id=employee_user_id,
            type_code=type_code,
            start_date=start_date,
            end_date=end_date,
            portion=portion,
            reason=arguments.get("reason"),
        )
    )


def cancel_report_leave(session, member_id, arguments: dict) -> dict:
    """Cancel a direct report's eligible leave sessions as their manager."""
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        leave_request_code = _uuid(arguments, "leave_request_code")
        session_ids = _uuid_list(arguments, "session_ids")
        reason = arguments["reason"]
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    return _cancelled_view(
        cancel_for_report(
            session,
            manager_user_id=member_id,
            leave_request_code=leave_request_code,
            session_ids=session_ids,
            reason=reason,
        )
    )


def approve_assigned_leave(session, member_id, arguments: dict) -> dict:
    """Approve the request currently assigned to this member."""
    return _decide_assigned(session, member_id, arguments, "approve")


def reject_assigned_leave(session, member_id, arguments: dict) -> dict:
    """Reject the request currently assigned to this member."""
    return _decide_assigned(session, member_id, arguments, "reject")


def _decide_assigned(session, member_id, arguments: dict, decision: str) -> dict:
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        if arguments.get("decision") != decision:
            raise ValueError("decision")
        leave_request_code = _uuid(arguments, "leave_request_code")
        comment = arguments.get("comment")
        reason = arguments.get("reason")
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    decided = decide(
        session,
        leave_request_code=leave_request_code,
        actor_user_id=member_id,
        actor_kind="manager",
        decision=decision,
        comment=comment,
        reason=reason,
    )
    if not decided.applied:
        raise DecisionConflict("leave request is no longer pending")
    return {
        "leave_request_code": decided.leave_request_code,
        "status": decided.status,
        "applied": decided.applied,
        "actor_kind": decided.actor_kind,
        "action_type": decided.action_type,
        "decided_at": decided.decided_at,
        "leave_request_action_id": decided.leave_request_action_id,
    }


def approve_hr_leave(session, member_id, arguments: dict) -> dict:
    """Approve an HR-routed leave request after explicit confirmation."""
    return _decide_hr(session, member_id, arguments, "approve")


def reject_hr_leave(session, member_id, arguments: dict) -> dict:
    """Reject an HR-routed leave request after explicit confirmation."""
    return _decide_hr(session, member_id, arguments, "reject")


def _decide_hr(session, member_id, arguments: dict, decision: str) -> dict:
    security.get_request_user({"member_id": str(member_id)}, session)
    try:
        if arguments.get("decision") != decision:
            raise ValueError("decision")
        leave_request_code = _uuid(arguments, "leave_request_code")
        comment = arguments.get("comment")
        reason = arguments.get("reason")
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc

    # The decision service revalidates the active HR Admin role at execution.
    decided = decide(
        session,
        leave_request_code=leave_request_code,
        actor_user_id=member_id,
        actor_kind="hr",
        decision=decision,
        comment=comment,
        reason=reason,
    )
    if not decided.applied:
        raise DecisionConflict("leave request is no longer pending")
    return {
        "leave_request_code": decided.leave_request_code,
        "status": decided.status,
        "applied": decided.applied,
        "actor_kind": decided.actor_kind,
        "action_type": decided.action_type,
        "decided_at": decided.decided_at,
        "leave_request_action_id": decided.leave_request_action_id,
    }


def _uuid(arguments: dict, name: str) -> uuid.UUID:
    return uuid.UUID(str(arguments[name]))


def _uuid_list(arguments: dict, name: str) -> list[uuid.UUID]:
    values = arguments[name]
    if type(values) is not list:
        raise TypeError(name)
    return [uuid.UUID(str(item)) for item in values]


HANDLERS = {
    SUBMIT_LEAVE_REQUEST: submit_own_leave,
    CANCEL_OWN_LEAVE: cancel_own_leave,
    APPROVE_ASSIGNED_LEAVE: approve_assigned_leave,
    REJECT_ASSIGNED_LEAVE: reject_assigned_leave,
    APPROVE_HR_LEAVE: approve_hr_leave,
    REJECT_HR_LEAVE: reject_hr_leave,
    SUBMIT_LEAVE_FOR_REPORT: submit_leave_for_report,
    CANCEL_REPORT_LEAVE: cancel_report_leave,
}

HANDLERS.update(EMPLOYEE_HANDLERS)
HANDLERS.update(PAYROLL_HANDLERS)

from services.ai.hr.mutations import HR_HANDLERS  # noqa: E402

HANDLERS.update(HR_HANDLERS)
