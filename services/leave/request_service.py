"""Leave request submission.

A submission reserves balance and leaves used quantity unchanged. The
request, its sessions, the reservation, the submit action, and the
``leave_submitted`` outbox row are written in one savepoint. The caller
owns the transaction. This module does not commit or roll back that
transaction, and it does not insert ``nc_notification``.

The policy id, leave type id, retroactive window, and expanded sessions
are copied onto the request. Later changes to the policy or the holiday
calendar do not rewrite those rows.

A reporting manager comes from ``resolve_reporting_manager``. That helper
reads ``reporting_manager_user_id``, which is not mapped on the employee
model until the migration cutover. A null result routes the request to HR
with no snapshotted approver. Active reviewers are listed on the outbox
event when any exist. An empty reviewer list still completes the submission
and still names the employee as a recipient. ``accessLevel`` is not read.

An employee submission eight or more calendar days after the earliest
session is refused. The approved exception path is ``submit_hr_exception``:
an active reviewer, ``hr_exception_by``, and ``hr_exception_reason``. A
second submission of the same active session conflicts. Replaying the
reservation for an existing request is the balance service, which returns
the cycle-1 rows and does not post them again.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_hr_reviewer, nc_leave_outbox
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user
from services.leave.balance_service import (
    BalanceNotFound,
    InsufficientBalance,
    reserve_request,
)
from services.leave.calendar import (
    CalendarRuleError,
    assess_retroactive_window,
    expand_sessions,
    total_quantity,
)
from services.leave.identity import (
    is_active_hr_reviewer,
    resolve_active_employee,
    resolve_reporting_manager,
)

_TYPE_CODES = frozenset({"CL", "SL", "EL"})
_ACTIVE_SESSION = "uq_nc_leave_request_day_active_session"
_TEXT_LIMIT = 500


class RequestError(ValueError):
    """The submission was refused."""

    status_code = 422


class RequestNotFound(RequestError):
    """The employee named by the exception does not exist."""

    status_code = 404


class RequestConflict(RequestError):
    """The session is occupied, or the balance cannot fund it."""

    status_code = 409


class RequestForbidden(RequestError):
    """The caller is not an active HR reviewer."""

    status_code = 403


@dataclass(frozen=True, slots=True)
class SubmittedSession:
    """One session stored for a submission."""

    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class SubmittedRequest:
    """A pending request and the sessions that were reserved."""

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    start_date: date
    end_date: date
    total_quantity: Decimal
    is_retroactive: bool
    is_hr_exception: bool
    sessions: tuple[SubmittedSession, ...]


def submit_request(
    session: Session,
    *,
    member_id: uuid.UUID,
    type_code: str,
    start_date: date,
    end_date: date,
    portion: str,
    reason: str | None = None,
    submitted_at: datetime | None = None,
) -> SubmittedRequest:
    """Submit leave for the active employee and reserve it.

    A retroactive gap longer than the policy window is refused here. That
    request is stored by ``submit_hr_exception``.
    """

    employee = resolve_active_employee(session, member_id)
    return _submit(
        session,
        employee=employee,
        submitted_by_user_id=employee.user_id,
        actor_kind="employee",
        type_code=type_code,
        start_date=start_date,
        end_date=end_date,
        portion=portion,
        reason=reason,
        submitted_at=submitted_at,
        hr_exception_reason=None,
        hr_exception_by=None,
    )


def submit_hr_exception(
    session: Session,
    *,
    reviewer_user_id: uuid.UUID,
    job_code: uuid.UUID,
    type_code: str,
    start_date: date,
    end_date: date,
    portion: str,
    hr_exception_reason: str,
    reason: str | None = None,
    submitted_at: datetime | None = None,
) -> SubmittedRequest:
    """Store a request older than the retroactive window.

    The caller must be an active HR reviewer. A gap inside the window is
    refused so the employee submission path remains the one that stores it.
    """

    if not is_active_hr_reviewer(session, reviewer_user_id):
        raise RequestForbidden("an active HR reviewer is required")
    employee = _employee_by_job_code(session, job_code)
    exception_reason = _text(
        hr_exception_reason,
        required=True,
        label="hr_exception_reason",
    )
    return _submit(
        session,
        employee=employee,
        submitted_by_user_id=reviewer_user_id,
        actor_kind="hr",
        type_code=type_code,
        start_date=start_date,
        end_date=end_date,
        portion=portion,
        reason=reason,
        submitted_at=submitted_at,
        hr_exception_reason=exception_reason,
        hr_exception_by=reviewer_user_id,
    )


def _submit(
    session: Session,
    *,
    employee: nc_EmployeeDetails,
    submitted_by_user_id: uuid.UUID,
    actor_kind: str,
    type_code: str,
    start_date: date,
    end_date: date,
    portion: str,
    reason: str | None,
    submitted_at: datetime | None,
    hr_exception_reason: str | None,
    hr_exception_by: uuid.UUID | None,
) -> SubmittedRequest:
    if type(type_code) is not str or type_code not in _TYPE_CODES:
        raise RequestError("leave type is not valid")
    submitted = _require_submitted_at(submitted_at)
    policy = _policy_on(session, submitted.date())
    try:
        sessions = expand_sessions(
            start_date,
            end_date,
            portion=portion,
            holidays=_current_holidays(session),
            saturday_is_weekend=policy.saturday_is_weekend,
            sunday_is_weekend=policy.sunday_is_weekend,
        )
    except CalendarRuleError as exc:
        raise RequestError(str(exc)) from exc
    leave_type = _leave_type(session, policy, type_code)
    window_days = _window_days(policy.retroactive_window_days)
    assessment = assess_retroactive_window(
        submitted.date(),
        sessions[0].leave_date,
        window_days,
    )
    if hr_exception_reason is None:
        if assessment.hr_exception_required:
            raise RequestError("retroactive request requires an HR exception")
    elif not assessment.hr_exception_required:
        raise RequestError(
            "an HR exception applies only outside the retroactive window"
        )
    leave_reason = _text(reason, required=False, label="reason")
    if assessment.is_retroactive and leave_reason is None:
        raise RequestError("a retroactive request requires a reason")
    routed_to, approver_id, recipients, reviewer_ids = _route(session, employee)
    quantity = total_quantity(sessions)
    try:
        with session.begin_nested():
            request = nc_leave_request(
                job_code=employee.job_code,
                leave_policy_id=policy.leave_policy_id,
                leave_type_id=leave_type.leave_type_id,
                type_code=leave_type.type_code,
                leave_year=sessions[0].leave_date.year,
                status="pending",
                reason=leave_reason,
                is_retroactive=assessment.is_retroactive,
                retroactive_window_days=window_days,
                is_hr_exception=hr_exception_reason is not None,
                hr_exception_reason=hr_exception_reason,
                hr_exception_by=hr_exception_by,
                routed_to=routed_to,
                assigned_approver_user_id=approver_id,
                submitted_by_user_id=submitted_by_user_id,
                submitted_at=submitted,
                start_date=sessions[0].leave_date,
                end_date=sessions[-1].leave_date,
                total_quantity=quantity,
                reservation_cycle=1,
            )
            session.add(request)
            session.flush()
            for item in sessions:
                session.add(
                    nc_leave_request_day(
                        leave_request_code=request.leave_request_code,
                        job_code=employee.job_code,
                        leave_date=item.leave_date,
                        session=item.session,
                        quantity=item.quantity,
                        blocks_calendar=True,
                    )
                )
            session.flush()
            reserve_request(
                session,
                leave_request_code=request.leave_request_code,
                actor_kind=actor_kind,
                actor_user_id=submitted_by_user_id,
            )
            session.add(
                nc_leave_request_action(
                    leave_request_code=request.leave_request_code,
                    action_type="submit",
                    actor_user_id=submitted_by_user_id,
                    actor_kind=actor_kind,
                )
            )
            _outbox(
                session,
                employee=employee,
                request=request,
                quantity=quantity,
                routed_to=routed_to,
                approver_id=approver_id,
                recipients=recipients,
                reviewer_ids=reviewer_ids,
            )
            stored = _stored_request(session, request)
    except IntegrityError as exc:
        if _is_active_session_conflict(exc):
            raise RequestConflict("leave session is already requested") from exc
        raise
    except (InsufficientBalance, BalanceNotFound) as exc:
        raise RequestConflict(str(exc)) from exc
    return stored


def _route(
    session: Session,
    employee: nc_EmployeeDetails,
) -> tuple[str, uuid.UUID | None, tuple[uuid.UUID, ...], tuple[uuid.UUID, ...]]:
    manager_id = resolve_reporting_manager(employee)
    if manager_id is not None:
        if session.get(nc_user, manager_id) is None:
            raise RequestError("reporting manager does not exist")
        return "manager", manager_id, (employee.user_id, manager_id), ()
    reviewer_ids = _active_reviewer_ids(session)
    return (
        "hr",
        None,
        _unique(employee.user_id, *reviewer_ids),
        reviewer_ids,
    )


def _outbox(
    session: Session,
    *,
    employee: nc_EmployeeDetails,
    request: nc_leave_request,
    quantity: Decimal,
    routed_to: str,
    approver_id: uuid.UUID | None,
    recipients: tuple[uuid.UUID, ...],
    reviewer_ids: tuple[uuid.UUID, ...],
) -> None:
    payload = {
        "leave_request_code": str(request.leave_request_code),
        "job_code": str(employee.job_code),
        "user_id": str(employee.user_id),
        "type_code": request.type_code,
        "leave_year": request.leave_year,
        "start_date": request.start_date.isoformat(),
        "end_date": request.end_date.isoformat(),
        "total_quantity": format(quantity, "f"),
        "routed_to": routed_to,
        "assigned_approver_user_id": None
        if approver_id is None
        else str(approver_id),
        "recipient_user_ids": [str(value) for value in recipients],
    }
    if routed_to == "hr":
        payload["hr_reviewer_user_ids"] = [str(value) for value in reviewer_ids]
    session.add(
        nc_leave_outbox(
            event_type="leave_submitted",
            idempotency_key=f"leave_submitted:{request.leave_request_code}",
            job_code=employee.job_code,
            leave_request_code=request.leave_request_code,
            payload=payload,
            status="pending",
        )
    )
    session.flush()


def _stored_request(session: Session, request: nc_leave_request) -> SubmittedRequest:
    days = session.scalars(
        select(nc_leave_request_day)
        .where(nc_leave_request_day.leave_request_code == request.leave_request_code)
        .order_by(nc_leave_request_day.leave_date, nc_leave_request_day.session)
    ).all()
    return SubmittedRequest(
        leave_request_code=request.leave_request_code,
        job_code=request.job_code,
        type_code=request.type_code,
        leave_year=request.leave_year,
        status=request.status,
        routed_to=request.routed_to,
        assigned_approver_user_id=request.assigned_approver_user_id,
        start_date=request.start_date,
        end_date=request.end_date,
        total_quantity=request.total_quantity,
        is_retroactive=request.is_retroactive,
        is_hr_exception=request.is_hr_exception,
        sessions=tuple(
            SubmittedSession(
                leave_request_day_id=day.leave_request_day_id,
                leave_date=day.leave_date,
                session=day.session,
                quantity=day.quantity,
            )
            for day in days
        ),
    )


def _employee_by_job_code(session: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    if type(job_code) is not uuid.UUID:
        raise RequestError("job_code must be a UUID")
    employee = session.get(nc_EmployeeDetails, job_code)
    if employee is None:
        raise RequestNotFound("employee does not exist")
    if employee.deleted is not False:
        raise RequestError("employee is not active")
    return employee


def _policy_on(session: Session, on: date) -> nc_leave_policy:
    rows = list(
        session.scalars(
            select(nc_leave_policy).where(
                nc_leave_policy.effective_from <= on,
                or_(
                    nc_leave_policy.effective_to.is_(None),
                    nc_leave_policy.effective_to >= on,
                ),
            )
        ).all()
    )
    if len(rows) != 1:
        raise RequestError(
            "leave policy effective on the submission date does not exist"
        )
    return rows[0]


def _leave_type(
    session: Session, policy: nc_leave_policy, type_code: str
) -> nc_leave_type:
    leave_type = session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policy.leave_policy_id,
            nc_leave_type.type_code == type_code,
        )
    ).one_or_none()
    if leave_type is None:
        raise RequestError("leave type does not exist")
    return leave_type


def _current_holidays(session: Session) -> tuple[date, ...]:
    return tuple(
        session.scalars(
            select(nc_company_holiday.holiday_date).where(
                nc_company_holiday.is_current.is_(True)
            )
        ).all()
    )


def _active_reviewer_ids(session: Session) -> tuple[uuid.UUID, ...]:
    return tuple(
        session.scalars(
            select(nc_leave_hr_reviewer.user_id)
            .where(nc_leave_hr_reviewer.is_active.is_(True))
            .order_by(nc_leave_hr_reviewer.user_id)
        ).all()
    )


def _window_days(value: object) -> int:
    if type(value) is not int or value < 0:
        raise RequestError("retroactive window is not valid")
    return value


def _require_submitted_at(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if type(value) is not datetime or value.tzinfo is None:
        raise RequestError("submitted_at must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _text(value: object, *, required: bool, label: str) -> str | None:
    if value is None:
        if required:
            raise RequestError(f"{label} is required")
        return None
    if type(value) is not str:
        raise RequestError(f"{label} must be a string")
    cleaned = value.strip()
    if cleaned == "":
        if required:
            raise RequestError(f"{label} is required")
        return None
    if len(cleaned) > _TEXT_LIMIT:
        raise RequestError(f"{label} must be at most {_TEXT_LIMIT} characters")
    return cleaned


def _unique(*values: uuid.UUID) -> tuple[uuid.UUID, ...]:
    ordered: list[uuid.UUID] = []
    for value in values:
        if value not in ordered:
            ordered.append(value)
    return tuple(ordered)


def _is_active_session_conflict(exc: IntegrityError) -> bool:
    original = exc.orig
    diagnostic = getattr(original, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == _ACTIVE_SESSION:
        return True
    return _ACTIVE_SESSION in str(original)
