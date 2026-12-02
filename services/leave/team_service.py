"""A manager's leave actions for their direct reports.

Rules (enforced here, never by the client):

* A "report" is an active employee whose ``reporting_manager_user_id`` is the
  signed-in manager. Indirect reports and anyone else are refused with the
  same not-found error, so the API does not reveal who reports to whom.
* The manager may read each report's balances and requests.
* Leave the manager applies for a report is stored as submitted by the
  manager (``actor_kind = manager``) and approved straight away by that
  manager, who is the report's assigned approver. The report is notified
  through the normal approval notification.
* A retroactive request outside the policy window still needs an HR
  exception; the manager cannot bypass it.
* The manager may cancel a report's pending leave, and approved leave only
  before it starts (the same limit an employee has). Later cancellations
  stay with HR.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_request import nc_leave_request
from models.user import nc_user
from services.leave.balance_service import BalanceView, list_balances
from services.leave.decision_service import decide
from services.leave.request_service import (
    CancellationResult,
    RequestError,
    RequestHistoryItem,
    RequestNotFound,
    SubmittedRequest,
    _as_of,
    _history_items,
    _optional_year,
    _perform,
    _request,
    _session_ids,
    _submit,
    _text,
)

MANAGER = "manager"
APPLIED_BY_MANAGER = "Applied and approved by the reporting manager"
_NOT_A_REPORT = "employee is not one of your direct reports"


@dataclass(frozen=True)
class TeamMember:
    user_id: uuid.UUID
    job_code: uuid.UUID
    name: str
    email: str | None
    balances: tuple[BalanceView, ...]
    requests: tuple[RequestHistoryItem, ...]


def _uuid(value: object, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise RequestError(f"{name} is not valid") from exc


def _active_manager(session: Session, manager_user_id: uuid.UUID) -> nc_user:
    manager = session.get(nc_user, manager_user_id)
    if manager is None or manager.deleted is not False:
        raise RequestNotFound(_NOT_A_REPORT)
    return manager


def _reports_query(manager_user_id: uuid.UUID, today: date):
    return (
        select(nc_EmployeeDetails, nc_user)
        .join(nc_user, nc_user.user_id == nc_EmployeeDetails.user_id)
        .where(
            nc_EmployeeDetails.reporting_manager_user_id == manager_user_id,
            nc_EmployeeDetails.user_id != manager_user_id,
            or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
            nc_user.deleted.is_(False),
            or_(
                nc_EmployeeDetails.last_working_date.is_(None),
                nc_EmployeeDetails.last_working_date >= today,
            ),
        )
    )


def require_direct_report(
    session: Session,
    *,
    manager_user_id: uuid.UUID,
    employee_user_id: uuid.UUID,
    today: date | None = None,
) -> nc_EmployeeDetails:
    """Return the report's employee row, or refuse with not-found."""
    manager_user_id = _uuid(manager_user_id, "manager_user_id")
    employee_user_id = _uuid(employee_user_id, "employee_user_id")
    _active_manager(session, manager_user_id)
    row = session.execute(
        _reports_query(manager_user_id, today or date.today()).where(
            nc_EmployeeDetails.user_id == employee_user_id
        )
    ).first()
    if row is None:
        raise RequestNotFound(_NOT_A_REPORT)
    return row[0]


def _name(employee: nc_EmployeeDetails, user: nc_user) -> str:
    name = (employee.full_name or "").strip()
    if not name:
        name = " ".join(p for p in (user.firstName, user.lastName) if p and p != "None").strip()
    return name or (user.emailID or "Team member")


def list_team(
    session: Session,
    *,
    manager_user_id: uuid.UUID,
    leave_year: int | None = None,
    today: date | None = None,
) -> tuple[TeamMember, ...]:
    """Each direct report with their balances and requests for the year."""
    manager_user_id = _uuid(manager_user_id, "manager_user_id")
    _active_manager(session, manager_user_id)
    year = _optional_year(leave_year) or datetime.now(timezone.utc).year
    rows = session.execute(_reports_query(manager_user_id, today or date.today())).all()
    team = []
    for employee, user in rows:
        requests = session.scalars(
            select(nc_leave_request)
            .where(
                nc_leave_request.job_code == employee.job_code,
                nc_leave_request.leave_year == year,
            )
            .order_by(nc_leave_request.start_date, nc_leave_request.leave_request_code)
        ).all()
        team.append(
            TeamMember(
                user_id=user.user_id,
                job_code=employee.job_code,
                name=_name(employee, user),
                email=user.emailID,
                balances=list_balances(session, job_code=employee.job_code, leave_year=year),
                requests=_history_items(session, list(requests)),
            )
        )
    return tuple(sorted(team, key=lambda member: member.name.lower()))


def apply_for_report(
    session: Session,
    *,
    manager_user_id: uuid.UUID,
    employee_user_id: uuid.UUID,
    type_code: str,
    start_date: date,
    end_date: date,
    portion: str,
    reason: str | None = None,
    submitted_at: datetime | None = None,
) -> SubmittedRequest:
    """Apply leave for a direct report; it is approved by the manager at once."""
    employee = require_direct_report(
        session, manager_user_id=manager_user_id, employee_user_id=employee_user_id
    )
    manager_user_id = _uuid(manager_user_id, "manager_user_id")
    submitted = _submit(
        session,
        employee=employee,
        submitted_by_user_id=manager_user_id,
        actor_kind=MANAGER,
        type_code=type_code,
        start_date=start_date,
        end_date=end_date,
        portion=portion,
        reason=reason,
        submitted_at=submitted_at,
        hr_exception_reason=None,
        hr_exception_by=None,
    )
    # The report's manager is the assigned approver; decide() re-checks that.
    decide(
        session,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=manager_user_id,
        actor_kind=MANAGER,
        decision="approve",
        comment=APPLIED_BY_MANAGER,
    )
    stored = _request(session, submitted.leave_request_code)
    session.refresh(stored)
    return replace(submitted, status=stored.status)


def cancel_for_report(
    session: Session,
    *,
    manager_user_id: uuid.UUID,
    leave_request_code: uuid.UUID,
    session_ids: list[uuid.UUID] | tuple[uuid.UUID, ...],
    reason: str,
    as_of: date | None = None,
) -> CancellationResult:
    """Cancel a direct report's pending leave, or approved leave before it starts."""
    selected = _session_ids(session_ids)
    stored_reason = _text(reason, required=True, label="reason")
    manager_user_id = _uuid(manager_user_id, "manager_user_id")
    request = _request(session, _uuid(leave_request_code, "leave_request_code"))
    owner = session.scalars(
        select(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == request.job_code)
    ).one_or_none()
    if owner is None:
        raise RequestNotFound("leave request does not exist")
    try:
        require_direct_report(
            session, manager_user_id=manager_user_id, employee_user_id=owner.user_id
        )
    except RequestNotFound as exc:
        # Same answer as a missing request: no hint about other teams.
        raise RequestNotFound("leave request does not exist") from exc
    return _perform(
        session,
        request=request,
        actor_user_id=manager_user_id,
        actor_kind=MANAGER,
        session_ids=selected,
        reason=stored_reason,
        on=_as_of(as_of),
    )


def list_direct_reports(
    session: Session,
    *,
    manager_user_id: uuid.UUID,
    today: date | None = None,
) -> list[dict]:
    """Who reports to this manager: names and job details only, no leave data (QA #20)."""
    from models.jobDetails import nc_job_role

    manager_user_id = _uuid(manager_user_id, "manager_user_id")
    _active_manager(session, manager_user_id)
    rows = session.execute(_reports_query(manager_user_id, today or date.today())).all()
    members = []
    for employee, user in rows:
        role = session.execute(
            select(nc_job_role).where(nc_job_role.job_code == employee.job_code)
        ).scalars().first()
        name = employee.full_name or " ".join(
            part for part in (employee.first_name, employee.last_name) if part
        )
        members.append({
            "user_id": str(user.user_id),
            "name": name or user.emailID,
            "job_title": getattr(role, "job_role", None),
            "work_email": user.emailID,
            "employee_code": employee.employee_code,
            "date_of_joining": employee.date_of_joining.isoformat() if employee.date_of_joining else None,
        })
    return sorted(members, key=lambda m: (m["name"] or "").lower())
