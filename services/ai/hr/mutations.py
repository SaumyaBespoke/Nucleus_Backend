"""Confirmed HR Admin / Super Admin writes started from chat.

Each handler runs only after the user pressed Confirm on the card. It rechecks
the signed-in member's authority, uses only the stored arguments, and calls the
same service the REST endpoints use. Nothing here commits; the confirmation
consumer commits once the result shape is valid.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

from services.employee.hr_updates import hr_update_employee

ADD_HOLIDAY = "add_company_holiday"
ADD_HOLIDAYS = "add_company_holidays"
MAX_HOLIDAYS_PER_CARD = 31
CORRECT_HOLIDAY = "correct_company_holiday"
REMOVE_HOLIDAY = "remove_company_holiday"
ADJUST_LEAVE_BALANCE = "adjust_leave_balance"
MARK_ENCASHED = "mark_leave_encashed"
CREATE_EMPLOYEE = "create_employee_profile"
UPDATE_EMPLOYEE = "update_employee_details"
REQUEST_REMOVAL = "request_employee_removal"
APPROVE_REMOVAL = "approve_employee_removal"
REJECT_REMOVAL = "reject_employee_removal"


def _invalid(exc: Exception | None = None):
    from services.ai.confirmation import ConfirmationInvalid

    error = ConfirmationInvalid()
    if exc is not None:
        raise error from exc
    raise error


def _date(arguments: dict, name: str) -> date:
    try:
        return date.fromisoformat(str(arguments[name]))
    except (KeyError, TypeError, ValueError) as exc:
        _invalid(exc)


def _text(value) -> str | None:
    return None if value is None else str(value)


HOLIDAY_CHANGED = (
    "That holiday was changed or deleted after this card was shown. Nothing was changed; "
    "ask again to see the current holidays."
)


def _holiday_call(operation, duplicate_date: str | None = None):
    """Run one holiday service call; turn its refusal into a plain HTTP error the chat can show.

    The service locks and re-reads the holiday row and re-checks HR Admin access, so a card that
    is out of date, a taken date or a demoted user is refused here, at Confirm, not trusted from
    the conversation.
    """
    from services.leave.policy_service import PolicyConflict, PolicyError, PolicyForbidden, PolicyNotFound

    try:
        return operation()
    except PolicyForbidden as exc:
        raise HTTPException(status_code=403, detail="Only an HR Admin can change company holidays.") from exc
    except PolicyNotFound as exc:
        raise HTTPException(status_code=404, detail="That holiday no longer exists. Nothing was changed.") from exc
    except PolicyConflict as exc:
        if "already uses that date" in str(exc):
            detail = f"{duplicate_date or 'That date'} is already a company holiday. Nothing was changed."
        else:
            detail = HOLIDAY_CHANGED
        raise HTTPException(status_code=409, detail=detail) from exc
    except PolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _holiday_id(arguments: dict) -> uuid.UUID:
    try:
        return uuid.UUID(str(arguments["holiday_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        _invalid(exc)


def add_company_holiday(session, member_id, arguments: dict) -> dict:
    from services.leave.policy_service import add_holiday

    holiday_date = _date(arguments, "holiday_date")
    record = _holiday_call(
        lambda: add_holiday(
            session,
            actor_user_id=member_id,
            holiday_date=holiday_date,
            holiday_name=str(arguments.get("holiday_name") or ""),
        ),
        duplicate_date=holiday_date.isoformat(),
    )
    return {
        "hr_action": "holiday_added",
        "summary": f"{record.holiday_name} added on {record.holiday_date.isoformat()}",
        "details": {
            "holiday_name": record.holiday_name,
            "holiday_date": record.holiday_date.isoformat(),
        },
    }


def add_company_holidays(session, member_id, arguments: dict) -> dict:
    """Add every holiday the card listed; report each one as added or not added.

    Each date is checked again here (the Holidays page or another card may have used it since
    the card was shown): a date that is now taken is reported, not duplicated. HR Admin access is
    re-checked by the service; a refusal there stops the whole card and nothing is saved.
    """
    from models.leave_policy import nc_company_holiday
    from services.leave.policy_service import PolicyConflict, PolicyError, PolicyForbidden, add_holiday

    items = arguments.get("holidays")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_HOLIDAYS_PER_CARD:
        _invalid()
    outcomes: dict[str, str] = {}
    added = 0
    for item in items:
        if not isinstance(item, dict):
            _invalid()
        holiday_date = _date(item, "holiday_date")
        name = str(item.get("holiday_name") or "")
        key = holiday_date.isoformat()
        try:
            record = add_holiday(session, actor_user_id=member_id, holiday_date=holiday_date, holiday_name=name)
        except PolicyForbidden as exc:
            raise HTTPException(status_code=403, detail="Only an HR Admin can change company holidays.") from exc
        except PolicyConflict:
            existing = (
                session.query(nc_company_holiday)
                .filter(nc_company_holiday.holiday_date == holiday_date, nc_company_holiday.is_current.is_(True))
                .first()
            )
            taken_by = f" ({existing.holiday_name})" if existing is not None else ""
            outcomes[key] = f"{name.strip()}: not added, already a company holiday{taken_by}"
            continue
        except PolicyError as exc:
            outcomes[key] = f"{name.strip()}: not added, {exc}"
            continue
        added += 1
        outcomes[key] = f"{record.holiday_name}: added"
    return {
        "hr_action": "holidays_added",
        "summary": f"{added} of {len(items)} holiday{'s' if len(items) != 1 else ''} added",
        "details": outcomes,
    }


def correct_company_holiday(session, member_id, arguments: dict) -> dict:
    from services.leave.policy_service import correct_holiday

    holiday_id = _holiday_id(arguments)
    holiday_date = _date(arguments, "holiday_date")
    record = _holiday_call(
        lambda: correct_holiday(
            session,
            actor_user_id=member_id,
            holiday_id=holiday_id,
            holiday_date=holiday_date,
            holiday_name=str(arguments.get("holiday_name") or ""),
            correction_reason=str(arguments.get("reason") or ""),
        ),
        duplicate_date=holiday_date.isoformat(),
    )
    return {
        "hr_action": "holiday_corrected",
        "summary": f"Holiday corrected to {record.holiday_name} on {record.holiday_date.isoformat()}",
        "details": {
            "holiday_name": record.holiday_name,
            "holiday_date": record.holiday_date.isoformat(),
            "previous_date": _text(arguments.get("previous_date")),
            "previous_name": _text(arguments.get("previous_name")),
        },
    }


def remove_company_holiday(session, member_id, arguments: dict) -> dict:
    """Delete (stop using) the exact holiday the card showed; the row is kept for audit."""
    from services.leave.policy_service import remove_holiday

    holiday_id = _holiday_id(arguments)
    shown = (_date(arguments, "holiday_date"), str(arguments.get("holiday_name") or ""))
    record = _holiday_call(lambda: remove_holiday(session, actor_user_id=member_id, holiday_id=holiday_id))
    if (record.holiday_date, record.holiday_name) != shown:
        # Holiday rows are never edited in place, so this means the stored arguments are not the
        # record the card described. The consumer rolls the removal back.
        raise HTTPException(status_code=409, detail=HOLIDAY_CHANGED)
    return {
        "hr_action": "holiday_removed",
        "summary": f"{record.holiday_name} on {record.holiday_date.isoformat()} deleted",
        "details": {
            "holiday_name": record.holiday_name,
            "holiday_date": record.holiday_date.isoformat(),
        },
    }


def _credit_date(leave_year: int) -> date:
    today = date.today()
    if today.year == leave_year:
        return today
    return date(leave_year, 12, 31) if today.year > leave_year else date(leave_year, 1, 1)


def _recheck_adjustment(session, member_id, arguments: dict, job_code, type_code: str, leave_year: int) -> None:
    """On Confirm: HR authority, the same employee and the same balance as the card showed.

    Anything that changed after the card was shown refuses the change (409) instead of
    applying it to a state the HR Admin never saw.
    """
    import security
    from services.employee.hr_updates import employee_by_job_code
    from services.leave.balance_service import BalanceNotFound, get_balance

    security.require_roles({"member_id": str(member_id)}, session, (security.HR_ADMIN,))
    employee = employee_by_job_code(session, job_code)
    shown_name = _text(arguments.get("employee_name"))
    current_name = employee.full_name or " ".join(p for p in (employee.first_name, employee.last_name) if p)
    if shown_name is None or shown_name != current_name:
        raise HTTPException(status_code=409, detail="The employee record changed after the card was shown. Ask again.")
    try:
        shown_available = Decimal(str(arguments["available_before"]))
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        _invalid(exc)
    try:
        available = get_balance(session, job_code=job_code, type_code=type_code,
                                leave_year=leave_year).available_quantity
    except BalanceNotFound:
        available = Decimal(0)
    if available != shown_available:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The balance changed after the card was shown ({shown_available} then, {available} now). "
                "Ask again to see the current balance."
            ),
        )


def adjust_leave_balance(session, member_id, arguments: dict) -> dict:
    """Add days as one HR credit, or remove them from the newest credits first."""
    from services.leave.adjustment_service import AdjustmentError, adjust_balance
    from services.leave.balance_service import get_balance

    try:
        job_code = uuid.UUID(str(arguments["job_code"]))
        type_code = str(arguments["type_code"])
        leave_year = int(arguments["leave_year"])
        quantity = Decimal(str(arguments["quantity"]))
        reason = str(arguments["reason"])
        token = str(arguments["token"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        _invalid(exc)
    if quantity == 0:
        _invalid()
    _recheck_adjustment(session, member_id, arguments, job_code, type_code, leave_year)

    if quantity > 0:
        adjust_balance(
            session,
            actor_user_id=member_id,
            job_code=job_code,
            type_code=type_code,
            leave_year=leave_year,
            quantity=quantity,
            reason=reason,
            token=token,
            credit_date=_credit_date(leave_year),
        )
    else:
        remaining = -quantity
        balance = get_balance(session, job_code=job_code, type_code=type_code, leave_year=leave_year)
        if balance.available_quantity < remaining:
            raise HTTPException(
                status_code=409,
                detail=f"Only {balance.available_quantity} days are available to remove",
            )
        buckets = sorted(
            (b for b in balance.buckets if b.available_quantity > 0),
            key=lambda b: b.credit_date,
            reverse=True,
        )
        for index, bucket in enumerate(buckets):
            if remaining <= 0:
                break
            take = min(remaining, bucket.available_quantity)
            try:
                adjust_balance(
                    session,
                    actor_user_id=member_id,
                    job_code=job_code,
                    type_code=type_code,
                    leave_year=leave_year,
                    quantity=-take,
                    reason=reason,
                    token=f"{token}-{index}",
                    leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                )
            except AdjustmentError:
                continue
            remaining -= take
        if remaining > 0:
            raise HTTPException(
                status_code=409,
                detail="Those days are reserved for pending leave and cannot be removed now",
            )

    after = get_balance(session, job_code=job_code, type_code=type_code, leave_year=leave_year)
    sign = "+" if quantity > 0 else ""
    name = _text(arguments.get("employee_name")) or "the employee"
    return {
        "hr_action": "leave_balance_adjusted",
        "summary": f"{name}: {sign}{quantity} {type_code} days, now {after.available_quantity} available",
        "details": {
            "employee_name": name,
            "leave_type": type_code,
            "leave_year": leave_year,
            "change": f"{sign}{quantity}",
            "available_before": _text(arguments.get("available_before")),
            "available_now": str(after.available_quantity),
            "reason": reason,
        },
    }


def mark_leave_encashed(session, member_id, arguments: dict) -> dict:
    """Record that pending EL days were encashed (paid outside Nucleus). HR Admin only.

    On Confirm: the HR Admin is re-checked, the employee must be the one the card named, and
    the pending quantity must still be what the card showed (409 otherwise). The service
    locks the balances, writes the ``encashment`` ledger rows and the history record.
    """
    import security
    from services.employee.hr_updates import employee_by_job_code
    from services.leave.encashment_service import EncashmentError, employee_name, mark_encashed

    try:
        job_code = uuid.UUID(str(arguments["job_code"]))
        quantity = Decimal(str(arguments["quantity"]))
        expected = Decimal(str(arguments["expected_pending"]))
        request_key = str(arguments["request_key"])
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        _invalid(exc)
    security.require_roles({"member_id": str(member_id)}, session, (security.HR_ADMIN,))
    employee = employee_by_job_code(session, job_code)
    shown_name = _text(arguments.get("employee_name"))
    if shown_name is None or shown_name != employee_name(employee):
        raise HTTPException(status_code=409, detail="The employee record changed after the card was shown. Ask again.")
    try:
        result = mark_encashed(
            session, actor_user_id=member_id, job_code=job_code, quantity=quantity,
            expected_pending=expected, request_key=f"chat:{request_key}",
        )
    except EncashmentError as exc:
        raise HTTPException(status_code=getattr(exc, "status_code", 422), detail=str(exc)) from exc
    record = result.record
    return {
        "hr_action": "leave_encashment_marked",
        "summary": (
            f"{shown_name}: {record.quantity} EL days marked as encashed; pending encashment is now "
            f"{record.pending_after}. Payment is handled outside Nucleus."
        ),
        "details": {
            "employee_name": shown_name,
            "employee_code": employee.employee_code,
            "encashed": str(record.quantity),
            "el_position_before": str(record.position_before),
            "el_position_after": str(record.position_after),
            "pending_before": str(record.pending_before),
            "pending_after": str(record.pending_after),
            "recorded_at": record.created_at.isoformat() if record.created_at else None,
        },
    }


def create_employee(session, member_id, arguments: dict) -> dict:
    """Create the login and profile. The initial password is random and never shown."""
    from services.people_admin import create_employee_profile, require_profile_creator

    actor = require_profile_creator({"member_id": str(member_id)}, session)
    manager = arguments.get("reporting_manager_user_id")
    joining = arguments.get("date_of_joining")
    try:
        manager_id = uuid.UUID(str(manager)) if manager else None
        joining_date = date.fromisoformat(str(joining)) if joining else None
    except (TypeError, ValueError) as exc:
        _invalid(exc)
    created = create_employee_profile(
        session,
        actor=actor,
        email=str(arguments.get("email") or ""),
        password=secrets.token_urlsafe(24),
        first_name=str(arguments.get("first_name") or ""),
        middle_name=_text(arguments.get("middle_name")),
        last_name=str(arguments.get("last_name") or ""),
        date_of_joining=joining_date,
        reporting_manager_user_id=manager_id,
    )
    return {
        "hr_action": "employee_created",
        "summary": f"{created['name']} created (employee #{created['employee_code']})",
        "details": {
            "name": created["name"],
            "email": created["email"],
            "employee_code": created["employee_code"],
            "role": created["role"],
            "date_of_joining": _text(created["date_of_joining"]),
            "reporting_manager": _text(arguments.get("reporting_manager_name")),
        },
    }


def update_employee_details(session, member_id, arguments: dict) -> dict:
    changes = arguments.get("changes")
    if not isinstance(changes, dict):
        _invalid()
    result = hr_update_employee(
        session,
        actor_user_id=member_id,
        job_code=arguments.get("job_code"),
        changes=changes,
    )
    return {
        "hr_action": "employee_updated",
        "summary": (
            f"{result['employee_name']}: {', '.join(c.replace('_', ' ') for c in result['changed'])} updated"
            if result["changed"]
            else f"{result['employee_name']}: already up to date"
        ),
        "details": {
            "employee_name": result["employee_name"],
            **{key: _text(value) for key, value in changes.items()},
        },
    }


def _removal_result(view: dict) -> dict:
    status = view["status"]
    action = {"approved": "employee_removed", "rejected": "removal_rejected"}.get(status, "removal_requested")
    summary = {
        "employee_removed": f"{view['target_name']} removed (account deactivated)",
        "removal_rejected": f"Removal of {view['target_name']} rejected",
        "removal_requested": f"Removal of {view['target_name']} sent to a Super Admin for approval",
    }[action]
    return {
        "hr_action": action,
        "summary": summary,
        "details": {
            "employee_name": view["target_name"],
            "status": status,
            "reason": view["reason"],
            "last_working_date": view["last_working_date"],
            "decision_note": view["decision_note"],
        },
    }


def request_employee_removal(session, member_id, arguments: dict) -> dict:
    from services.people_removal import request_removal

    lwd = arguments.get("last_working_date")
    try:
        last_working = date.fromisoformat(str(lwd)) if lwd else None
    except ValueError as exc:
        _invalid(exc)
    view = request_removal(
        session,
        current_user={"member_id": str(member_id)},
        target_user_id=arguments.get("target_user_id"),
        reason=str(arguments.get("reason") or ""),
        last_working_date=last_working,
    )
    return _removal_result(view)


def approve_employee_removal(session, member_id, arguments: dict) -> dict:
    from services.people_removal import approve_removal

    return _removal_result(approve_removal(
        session, current_user={"member_id": str(member_id)},
        request_id=arguments.get("request_id"), note=_text(arguments.get("note")),
    ))


def reject_employee_removal(session, member_id, arguments: dict) -> dict:
    from services.people_removal import reject_removal

    return _removal_result(reject_removal(
        session, current_user={"member_id": str(member_id)},
        request_id=arguments.get("request_id"), note=_text(arguments.get("note")),
    ))


HR_HANDLERS = {
    REQUEST_REMOVAL: request_employee_removal,
    APPROVE_REMOVAL: approve_employee_removal,
    REJECT_REMOVAL: reject_employee_removal,
    ADD_HOLIDAY: add_company_holiday,
    ADD_HOLIDAYS: add_company_holidays,
    CORRECT_HOLIDAY: correct_company_holiday,
    REMOVE_HOLIDAY: remove_company_holiday,
    ADJUST_LEAVE_BALANCE: adjust_leave_balance,
    MARK_ENCASHED: mark_leave_encashed,
    CREATE_EMPLOYEE: create_employee,
    UPDATE_EMPLOYEE: update_employee_details,
}
