"""Employee removal with Super Admin approval (QA #21).

* An active HR Admin raises a removal request; it waits for a Super Admin.
* An active Super Admin approves or rejects it. A Super Admin's own request is
  applied at once (they are the approver).
* Removal is a deactivation, not a delete: the login can no longer sign in and
  the employee record is marked deleted, so lists and searches skip them while
  payslip, leave and audit history stay.

Safeguards: nobody removes themselves; a Super Admin cannot be removed here;
a manager with active direct reports must have them reassigned first; only
one open request per person.

Functions flush but never commit; the caller (endpoint or confirmation
consumer) commits.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy.orm import Session

import security
from models.employee_removal import nc_employee_removal_request
from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from services.personal_info import not_deleted

REQUESTER_LEVELS = (security.HR_ADMIN, security.ORGANIZATION_ADMIN)
APPROVER_LEVELS = (security.ORGANIZATION_ADMIN,)


def _active_actor(current_user: dict, db: Session, levels: tuple[int, ...]):
    actor = security.require_roles(current_user, db, levels)
    if not security.account_is_active(actor):
        raise HTTPException(status_code=403, detail="Access denied")
    return actor


def _uuid(value, label: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=f"{label} not found") from exc


def _name(user: nc_user, employee: nc_EmployeeDetails | None) -> str:
    if employee is not None and employee.full_name:
        return employee.full_name
    return " ".join(p for p in (user.firstName, user.lastName) if p and p != "None") or user.emailID


def _employee_for(db: Session, user_id) -> nc_EmployeeDetails | None:
    return (
        db.query(nc_EmployeeDetails)
        .filter(nc_EmployeeDetails.user_id == user_id, not_deleted(nc_EmployeeDetails.deleted))
        .first()
    )


def active_direct_reports(db: Session, user_id) -> list[str]:
    rows = (
        db.query(nc_EmployeeDetails)
        .join(nc_user, nc_user.user_id == nc_EmployeeDetails.user_id)
        .filter(
            nc_EmployeeDetails.reporting_manager_user_id == user_id,
            not_deleted(nc_EmployeeDetails.deleted),
            nc_user.deleted.is_(False),
        )
        .all()
    )
    return [r.full_name or f"{r.first_name or ''} {r.last_name or ''}".strip() for r in rows]


def check_removable(db: Session, *, actor, target_user_id) -> tuple[nc_user, nc_EmployeeDetails | None]:
    """Refuse removals that must not happen. Returns the target login and profile."""
    target_id = _uuid(target_user_id, "Employee")
    target = db.get(nc_user, target_id)
    if target is None or target.deleted:
        raise HTTPException(status_code=404, detail="Employee not found")
    if str(target.user_id) == str(actor.user_id):
        raise HTTPException(status_code=409, detail="You cannot remove your own account")
    if target.accessLevel == security.ORGANIZATION_ADMIN:
        raise HTTPException(status_code=409, detail="A Super Admin cannot be removed here")
    reports = active_direct_reports(db, target.user_id)
    if reports:
        names = ", ".join(reports[:5]) + ("…" if len(reports) > 5 else "")
        raise HTTPException(
            status_code=409,
            detail=f"Reassign their {len(reports)} direct report(s) first: {names}",
        )
    pending = (
        db.query(nc_employee_removal_request)
        .filter(
            nc_employee_removal_request.target_user_id == target.user_id,
            nc_employee_removal_request.status == "pending",
        )
        .first()
    )
    if pending is not None:
        raise HTTPException(status_code=409, detail="A removal request for this person is already waiting")
    return target, _employee_for(db, target.user_id)


def _deactivate(db: Session, target: nc_user, employee: nc_EmployeeDetails | None, actor, last_working_date):
    now = datetime.now(timezone.utc)
    target.status = 0
    target.deleted = True
    if hasattr(target, "updated_by"):
        target.updated_by = actor.user_id
    if employee is not None:
        if last_working_date is not None and employee.last_working_date is None:
            employee.last_working_date = last_working_date
        employee.deleted = True
        employee.updated_by = actor.user_id
        employee.update_time = now


def _person(db: Session | None, user_id) -> str | None:
    if db is None or user_id is None:
        return None
    user = db.get(nc_user, user_id)
    if user is None:
        return None
    return " ".join(p for p in (user.firstName, user.lastName) if p and p != "None") or user.emailID


def request_view(row: nc_employee_removal_request, db: Session | None = None) -> dict:
    return {
        "request_id": str(row.request_id),
        "target_user_id": str(row.target_user_id),
        "target_name": row.target_name,
        "reason": row.reason,
        "last_working_date": row.last_working_date.isoformat() if row.last_working_date else None,
        "status": row.status,
        "requested_by": str(row.requested_by),
        "requested_by_name": _person(db, row.requested_by),
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "decided_by": str(row.decided_by) if row.decided_by else None,
        "decided_by_name": _person(db, row.decided_by),
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "decision_note": row.decision_note,
    }


def request_removal(
    db: Session,
    *,
    current_user: dict,
    target_user_id,
    reason: str,
    last_working_date: date | None = None,
) -> dict:
    """HR Admin: create a pending request. Super Admin: remove at once."""
    actor = _active_actor(current_user, db, REQUESTER_LEVELS)
    reason = (reason or "").strip()
    if not reason or len(reason) > 500:
        raise HTTPException(status_code=422, detail="A reason (up to 500 characters) is required")
    target, employee = check_removable(db, actor=actor, target_user_id=target_user_id)
    row = nc_employee_removal_request(
        target_user_id=target.user_id,
        target_job_code=employee.job_code if employee is not None else None,
        target_name=_name(target, employee),
        reason=reason,
        last_working_date=last_working_date,
        status="pending",
        requested_by=actor.user_id,
    )
    db.add(row)
    db.flush()
    if actor.accessLevel == security.ORGANIZATION_ADMIN:
        row.status = "approved"
        row.decided_by = actor.user_id
        row.decided_at = datetime.now(timezone.utc)
        row.decision_note = "Removed directly by a Super Admin"
        _deactivate(db, target, employee, actor, last_working_date)
        db.flush()
    return request_view(row, db)


def _pending(db: Session, request_id) -> nc_employee_removal_request:
    row = db.get(nc_employee_removal_request, _uuid(request_id, "Removal request"))
    if row is None:
        raise HTTPException(status_code=404, detail="Removal request not found")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail=f"This request is already {row.status}")
    return row


def approve_removal(db: Session, *, current_user: dict, request_id, note: str | None = None) -> dict:
    """Super Admin: approve and deactivate. Safeguards are checked again now."""
    actor = _active_actor(current_user, db, APPROVER_LEVELS)
    row = _pending(db, request_id)
    target = db.get(nc_user, row.target_user_id)
    if target is None or target.deleted:
        row.status = "cancelled"
        row.decided_by = actor.user_id
        row.decided_at = datetime.now(timezone.utc)
        row.decision_note = "The account was already removed"
        db.flush()
        return request_view(row, db)
    # Re-check (e.g. new direct reports since the request) without the pending-duplicate rule.
    if str(target.user_id) == str(actor.user_id):
        raise HTTPException(status_code=409, detail="You cannot remove your own account")
    if target.accessLevel == security.ORGANIZATION_ADMIN:
        raise HTTPException(status_code=409, detail="A Super Admin cannot be removed here")
    reports = active_direct_reports(db, target.user_id)
    if reports:
        raise HTTPException(status_code=409, detail=f"Reassign their {len(reports)} direct report(s) first")
    _deactivate(db, target, _employee_for(db, target.user_id), actor, row.last_working_date)
    row.status = "approved"
    row.decided_by = actor.user_id
    row.decided_at = datetime.now(timezone.utc)
    row.decision_note = (note or "").strip() or None
    db.flush()
    return request_view(row, db)


def reject_removal(db: Session, *, current_user: dict, request_id, note: str | None = None) -> dict:
    actor = _active_actor(current_user, db, APPROVER_LEVELS)
    row = _pending(db, request_id)
    row.status = "rejected"
    row.decided_by = actor.user_id
    row.decided_at = datetime.now(timezone.utc)
    row.decision_note = (note or "").strip() or None
    db.flush()
    return request_view(row, db)


def list_removal_requests(db: Session, *, current_user: dict, status: str | None = "pending") -> list[dict]:
    """Super Admin sees every request; HR Admin sees the ones they raised."""
    actor = _active_actor(current_user, db, REQUESTER_LEVELS)
    query = db.query(nc_employee_removal_request)
    if actor.accessLevel != security.ORGANIZATION_ADMIN:
        query = query.filter(nc_employee_removal_request.requested_by == actor.user_id)
    if status:
        query = query.filter(nc_employee_removal_request.status == status)
    rows = query.order_by(nc_employee_removal_request.requested_at.desc()).limit(100).all()
    return [request_view(r, db) for r in rows]
