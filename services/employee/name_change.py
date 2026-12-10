"""Legal name-change requests with HR approval."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import security
from models.employee_name_change import nc_employee_name_change_request
from models.employeeDetails import nc_EmployeeDetails
from models.profileChange import nc_ProfileChange
from services.notifications.inbox import (
    EMPLOYEE_PROFILE_DESTINATION,
    MODULE_EMPLOYEE_DETAILS,
    create_in_app_notification,
)
from services.personal_info import (
    actor_id,
    build_full_name,
    finalize_update,
    not_deleted,
    resolve_employee,
    track,
)


class NameChangeError(ValueError):
    status_code = 422


def _strip_name(value: str | None, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise HTTPException(status_code=422, detail="Name fields cannot be empty")
        return None
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise HTTPException(status_code=422, detail="Name fields cannot be empty")
        return None
    return cleaned[:50]


def serialize_name_change(row: nc_employee_name_change_request) -> dict:
    return {
        "request_id": str(row.request_id),
        "job_code": str(row.job_code),
        "employee_user_id": str(row.employee_user_id),
        "current_first_name": row.current_first_name,
        "current_middle_name": row.current_middle_name,
        "current_last_name": row.current_last_name,
        "proposed_first_name": row.proposed_first_name,
        "proposed_middle_name": row.proposed_middle_name,
        "proposed_last_name": row.proposed_last_name,
        "proposed_full_name": build_full_name(
            row.proposed_first_name, row.proposed_middle_name, row.proposed_last_name
        ),
        "status": row.status,
        "employee_note": row.employee_note,
        "decision_note": row.decision_note,
        "requested_at": row.requested_at.isoformat() if row.requested_at else None,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
        "decided_by": str(row.decided_by) if row.decided_by else None,
    }


def _notify_hr_admins(session: Session, *, request_id: uuid.UUID, employee_name: str) -> None:
    for hr_id in security.hr_admin_user_ids(session):
        create_in_app_notification(
            session,
            recipient_user_id=hr_id,
            module=MODULE_EMPLOYEE_DETAILS,
            notification_type="name_change_pending",
            title="Name change request pending",
            body="An employee submitted a legal name-change request for review.",
            resource_key=f"name_change_pending:{request_id}:{hr_id}",
            destination=EMPLOYEE_PROFILE_DESTINATION,
        )


def _notify_employee(
    session: Session,
    *,
    employee_user_id: uuid.UUID,
    request_id: uuid.UUID,
    approved: bool,
) -> None:
    create_in_app_notification(
        session,
        recipient_user_id=employee_user_id,
        module=MODULE_EMPLOYEE_DETAILS,
        notification_type="name_change_approved" if approved else "name_change_rejected",
        title="Name change approved" if approved else "Name change rejected",
        body=(
            "Your legal name-change request was approved."
            if approved
            else "Your legal name-change request was rejected. Your current name is unchanged."
        ),
        resource_key=f"name_change_decision:{request_id}",
        destination=EMPLOYEE_PROFILE_DESTINATION,
    )


def submit_name_change_request(
    session: Session,
    *,
    current_user: dict,
    first_name: str,
    last_name: str,
    middle_name: str | None = None,
    employee_note: str | None = None,
) -> nc_employee_name_change_request:
    """Employee submits a pending legal name change for their own profile."""
    employee = resolve_employee(current_user, session, None)
    actor = actor_id(current_user)
    if employee.user_id is None or str(employee.user_id) != str(actor):
        raise HTTPException(status_code=403, detail="Not allowed to request a name change for this profile")

    proposed_first = _strip_name(first_name, required=True)
    proposed_last = _strip_name(last_name, required=True)
    proposed_middle = _strip_name(middle_name, required=False)
    note = (employee_note or "").strip()[:500] or None

    current_first = (employee.first_name or "").strip()
    current_last = (employee.last_name or "").strip()
    if not current_first or not current_last:
        raise HTTPException(status_code=422, detail="Current employee name is incomplete")

    if (
        proposed_first == current_first
        and (proposed_middle or None) == ((employee.middle_name or "").strip() or None)
        and proposed_last == current_last
    ):
        raise HTTPException(status_code=422, detail="Proposed name matches the current name")

    pending = session.scalars(
        select(nc_employee_name_change_request).where(
            nc_employee_name_change_request.job_code == employee.job_code,
            nc_employee_name_change_request.status == "pending",
        )
    ).first()
    if pending is not None:
        raise HTTPException(
            status_code=409,
            detail="A pending name-change request already exists",
        )

    row = nc_employee_name_change_request(
        request_id=uuid.uuid4(),
        job_code=employee.job_code,
        employee_user_id=employee.user_id,
        current_first_name=current_first[:50],
        current_middle_name=((employee.middle_name or "").strip() or None),
        current_last_name=current_last[:50],
        proposed_first_name=proposed_first,
        proposed_middle_name=proposed_middle,
        proposed_last_name=proposed_last,
        status="pending",
        employee_note=note,
        requested_by=actor,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="A pending name-change request already exists",
        ) from exc

    session.add(
        nc_ProfileChange(
            entity="name_change_request",
            record_id=str(row.request_id),
            changed_fields=["submitted", "proposed_first_name", "proposed_last_name"],
            actor=actor,
        )
    )
    _notify_hr_admins(
        session,
        request_id=row.request_id,
        employee_name=build_full_name(current_first, employee.middle_name, current_last),
    )
    return row


def list_my_name_change_requests(session: Session, *, current_user: dict) -> list[dict]:
    actor = actor_id(current_user)
    rows = session.scalars(
        select(nc_employee_name_change_request)
        .where(nc_employee_name_change_request.employee_user_id == actor)
        .order_by(
            nc_employee_name_change_request.requested_at.desc(),
            nc_employee_name_change_request.request_id.desc(),
        )
        .limit(50)
    ).all()
    return [serialize_name_change(row) for row in rows]


def list_pending_name_change_requests(session: Session, *, current_user: dict) -> list[dict]:
    security.require_roles(current_user, session, (security.HR_ADMIN,))
    rows = session.scalars(
        select(nc_employee_name_change_request)
        .where(nc_employee_name_change_request.status == "pending")
        .order_by(
            nc_employee_name_change_request.requested_at.asc(),
            nc_employee_name_change_request.request_id.asc(),
        )
        .limit(100)
    ).all()
    return [serialize_name_change(row) for row in rows]


def _lock_pending(session: Session, request_id: uuid.UUID) -> nc_employee_name_change_request:
    """Lock the request row (SELECT ... FOR UPDATE) and require it to still be pending.

    A second, concurrent approve/reject waits on the lock, then re-reads the row
    (populate_existing) and sees it is no longer pending, so only one decision wins.
    """
    row = session.scalars(
        select(nc_employee_name_change_request)
        .where(nc_employee_name_change_request.request_id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Name-change request not found")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="Name-change request is no longer pending")
    return row


OWN_NAME_CHANGE = "Your own name-change request must be decided by another HR Admin."


def _refuse_own_decision(row: nc_employee_name_change_request, actor) -> None:
    """An HR Admin never approves or rejects their own legal-name change (no self-approval)."""
    if str(row.employee_user_id) == str(actor):
        raise HTTPException(status_code=403, detail=OWN_NAME_CHANGE)


def approve_name_change(
    session: Session,
    *,
    current_user: dict,
    request_id: uuid.UUID,
    decision_note: str | None = None,
) -> dict:
    security.require_roles(current_user, session, (security.HR_ADMIN,))
    actor = actor_id(current_user)
    row = _lock_pending(session, request_id)
    _refuse_own_decision(row, actor)
    employee = session.scalars(
        select(nc_EmployeeDetails).where(
            nc_EmployeeDetails.job_code == row.job_code,
            not_deleted(nc_EmployeeDetails.deleted),
        )
    ).first()
    if employee is None:
        raise HTTPException(status_code=404, detail="Employee profile not found")

    changed: list[str] = []
    track(employee, "first_name", row.proposed_first_name, changed)
    track(employee, "middle_name", row.proposed_middle_name, changed)
    track(employee, "last_name", row.proposed_last_name, changed)
    track(
        employee,
        "full_name",
        build_full_name(row.proposed_first_name, row.proposed_middle_name, row.proposed_last_name),
        changed,
    )
    finalize_update(employee, changed, actor, "employee", employee.job_code, session)

    row.status = "approved"
    row.decided_by = actor
    row.decided_at = datetime.now(timezone.utc)
    row.decision_note = (decision_note or "").strip()[:500] or None
    session.add(
        nc_ProfileChange(
            entity="name_change_request",
            record_id=str(row.request_id),
            changed_fields=["approved", *changed],
            actor=actor,
        )
    )
    _notify_employee(
        session,
        employee_user_id=row.employee_user_id,
        request_id=row.request_id,
        approved=True,
    )
    return serialize_name_change(row)


def reject_name_change(
    session: Session,
    *,
    current_user: dict,
    request_id: uuid.UUID,
    decision_note: str | None = None,
) -> dict:
    security.require_roles(current_user, session, (security.HR_ADMIN,))
    actor = actor_id(current_user)
    row = _lock_pending(session, request_id)
    _refuse_own_decision(row, actor)
    row.status = "rejected"
    row.decided_by = actor
    row.decided_at = datetime.now(timezone.utc)
    row.decision_note = (decision_note or "").strip()[:500] or None
    session.add(
        nc_ProfileChange(
            entity="name_change_request",
            record_id=str(row.request_id),
            changed_fields=["rejected"],
            actor=actor,
        )
    )
    _notify_employee(
        session,
        employee_user_id=row.employee_user_id,
        request_id=row.request_id,
        approved=False,
    )
    return serialize_name_change(row)
