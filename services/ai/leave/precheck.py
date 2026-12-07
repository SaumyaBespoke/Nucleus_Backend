"""Check a leave change exactly as Confirm will run it, before a Confirm card is shown.

The assistant used to show a Confirm card first and only hit the leave
service's rules when the user pressed Confirm (QA sheet: past dates, duplicate
or overlapping requests, next year's dates, over-long reasons, cancelling leave
that already started). Here the real service call runs inside a savepoint that
is always rolled back, so nothing is stored, and any refusal comes back as one
plain, definite sentence the assistant relays instead of a Confirm card.

The service still applies every rule again when the user confirms.
"""

from __future__ import annotations

import logging
from datetime import date

from sqlalchemy import select

from services.leave.request_service import RequestError

logger = logging.getLogger(__name__)

_TEXT_LIMIT = 500


def _fmt(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def precheck_leave_change(db, run, *, start_date: date | None = None, end_date: date | None = None,
                          job_code=None, today: date | None = None) -> dict | None:
    """Run ``run()`` in a rolled-back savepoint. Return ``{"error": ...}`` if the service refuses it."""
    try:
        savepoint = db.begin_nested()
    except Exception:  # noqa: BLE001 - no real transaction (e.g. a stub session): confirm re-checks
        return None
    try:
        run()
    except RequestError as exc:
        savepoint.rollback()
        return {
            "error": explain_refusal(
                str(exc), db=db, start_date=start_date, end_date=end_date, job_code=job_code, today=today
            ),
            "refused": True,
        }
    except Exception:  # noqa: BLE001 - anything unexpected is left to the real confirm step
        logger.warning("leave precheck could not run", exc_info=True)
        savepoint.rollback()
        return None
    savepoint.rollback()
    return None


def explain_refusal(message: str, *, db=None, start_date=None, end_date=None, job_code=None,
                    today: date | None = None) -> str:
    """Turn a leave-service refusal into one definite sentence for the user."""
    text = (message or "").strip()
    low = text.lower()
    today = today or date.today()
    if "retroactive request requires an hr exception" in low:
        when = _fmt(start_date) if start_date else "that date"
        return (
            f"Leave cannot be applied for {when}: it is more than 7 days in the past. "
            "Only HR Admin can record leave that old."
        )
    if "retroactive request requires a reason" in low:
        return "Leave for a past date needs a reason. Ask the user for the reason, then prepare it again."
    if "already requested" in low:
        overlap = _overlap_text(db, job_code, start_date, end_date)
        return (
            f"You already have leave on {overlap}. A second request for the same days is not allowed; "
            "the existing request is unchanged."
        )
    if "leave balance does not exist" in low:
        year = start_date.year if start_date else None
        if year and year != today.year:
            return (
                f"Leave for {year} cannot be applied yet: the {year} leave balance has not been opened. "
                f"Leave can be applied for dates in {today.year} only."
            )
        return "No leave balance is set up for this year. Please contact HR Admin."
    if "insufficient available quantity" in low:
        return "There is not enough leave balance for these dates. The request was not prepared."
    if "cross 31 december" in low:
        return "One leave request cannot cross 31 December. Split it into two requests, one per year."
    if "at most" in low and "characters" in low and "reason" in low:
        return f"The reason is too long. It must be at most {_TEXT_LIMIT} characters; please shorten it."
    if "dates have already passed" in low:
        return "This leave is in the past, so it cannot be cancelled. Please contact HR Admin."
    if "cannot cancel approved leave on or after the start date" in low:
        return (
            "Approved leave can be cancelled only before it starts (policy section 3.7). "
            "This leave has already started, so please contact HR Admin."
        )
    if "only a pending or approved request can be cancelled" in low:
        return "Only pending or approved leave can be cancelled. This request is already closed."
    if "session is already cancelled" in low:
        return "Those days are already cancelled."
    if "does not exist" in low and "leave request" in low:
        return "That leave request was not found."
    return f"This leave change is not allowed: {text}."


def _overlap_text(db, job_code, start_date, end_date) -> str:
    fallback = (
        f"{_fmt(start_date)}" + (f" to {_fmt(end_date)}" if end_date and end_date != start_date else "")
        if start_date else "those days"
    )
    if db is None or job_code is None or start_date is None:
        return fallback
    try:
        from models.leave_request import nc_leave_request, nc_leave_request_day

        rows = db.execute(
            select(nc_leave_request_day.leave_date, nc_leave_request.status)
            .join(nc_leave_request, nc_leave_request.leave_request_code == nc_leave_request_day.leave_request_code)
            .where(
                nc_leave_request_day.job_code == job_code,
                nc_leave_request_day.blocks_calendar.is_(True),
                nc_leave_request_day.leave_date >= start_date,
                nc_leave_request_day.leave_date <= (end_date or start_date),
            )
            .order_by(nc_leave_request_day.leave_date)
        ).all()
    except Exception:  # noqa: BLE001
        return fallback
    if not rows:
        return fallback
    seen: dict[date, str] = {}
    for day, status in rows:
        seen.setdefault(day, status)
    return ", ".join(f"{_fmt(d)} ({s})" for d, s in seen.items())


def already_decided(db, leave_request_code, *, member_id=None, hr: bool = False) -> dict | None:
    """Refuse a second decision before any Confirm card (QA: approving an already-approved request).

    The decision service returns a non-pending request unchanged, so without this the
    assistant showed a Confirm card that did nothing. Only the assigned approver (or HR,
    for the HR tools) is told the status; anyone else gets no hint and the normal flow.
    """
    try:
        from models.leave_request import nc_leave_request

        request = db.get(nc_leave_request, leave_request_code)
    except Exception:  # noqa: BLE001 - the confirm step re-checks everything
        return None
    if request is None or request.status == "pending":
        return None
    if not hr and str(request.assigned_approver_user_id) != str(member_id):
        return None
    when = getattr(request, "decided_at", None)
    on = f" on {when.day} {when:%b %Y}" if when else ""
    period = _fmt(request.start_date) + (
        f" to {_fmt(request.end_date)}" if request.end_date and request.end_date != request.start_date else ""
    )
    return {
        "error": (
            f"This leave request ({period}) is already {request.status}{on}. A decision is made only once; "
            "approving or rejecting it again changes nothing, so no change was prepared."
        ),
        "refused": True,
        "status": request.status,
    }
