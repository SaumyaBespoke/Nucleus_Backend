"""Safe failures for the unified assistant.

Unexpected exceptions and HTTP 500 details never enter the model transcript.
Only the approved 403, 404, and 409 sentences below are repeated. Every other
failure uses the caller's generic message. A failed tool rolls the request
session back so the next read is not stuck in an aborted transaction. This
module does not commit.
"""

from fastapi import HTTPException

from schemas.ai.assistant import dump_tool_result


_PUBLIC_STATUSES = frozenset({403, 404, 409})
_PUBLIC_MESSAGES = frozenset({
    "Access denied",
    "Employee profile not found",
    "Inactive Payroll Admin cannot access payroll",
    "Inactive account cannot run the payslip workflow",
    "Payroll run not found",
    "No active employee record exists for this user",
    "Multiple active employee records exist for this user",
    "Multiple employee records exist for this user",
    "Multiple job roles exist for this employee",
    "leave request does not exist",
    "an active employee or HR Admin is required",
    "HR Admin access is required",
    "policy document does not exist",
    "actor is not the assigned approver",
    "a manager cannot decide a request routed to HR",
    "Your own employment details must be changed by another HR Admin.",
    "Your own name-change request must be decided by another HR Admin.",
})


def public_error(exc: BaseException, fallback: str) -> str:
    """Return an approved access sentence, or the fallback for every other failure."""
    status = getattr(exc, "status_code", None)
    if status not in _PUBLIC_STATUSES:
        return fallback
    detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
    if not isinstance(detail, str):
        return fallback
    text = " ".join(detail.split())
    if text not in _PUBLIC_MESSAGES:
        return fallback
    return text


def rollback_session(db) -> None:
    """End an aborted read transaction. A missing rollback method is ignored."""
    rollback = getattr(db, "rollback", None)
    if not callable(rollback):
        return
    try:
        rollback()
    except Exception:
        return


def tool_result(db, call, fallback: str) -> str:
    """Run one read and return JSON the model can use."""
    try:
        return dump_tool_result(call())
    except HTTPException as exc:
        rollback_session(db)
        # Surface field validation so the assistant can explain without inventing values.
        if exc.status_code == 422 and isinstance(exc.detail, str) and exc.detail.strip():
            return dump_tool_result(
                {
                    "error": " ".join(exc.detail.split()),
                    "validation_failed": True,
                }
            )
        return dump_tool_result({"error": public_error(exc, fallback)})
    except Exception as exc:
        rollback_session(db)
        return dump_tool_result({"error": public_error(exc, fallback)})

