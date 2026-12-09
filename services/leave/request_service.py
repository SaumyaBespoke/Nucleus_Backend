"""Leave request submission and cancellation.

A submission reserves balance and leaves used quantity unchanged. The
request, its sessions, the reservation, the submit action, and the
``leave_submitted`` outbox row are written in one savepoint. Cancellation
of the selected sessions, the ledger release or restoration, and the
``leave_cancelled`` outbox row are written in one savepoint. The caller
owns the transaction. This module does not commit or roll back that
transaction, and it does not insert ``nc_notification``.

The policy id, leave type id, retroactive window, and expanded sessions
are copied onto the request. Later changes to the policy or the holiday
calendar do not rewrite those rows.

A reporting manager comes from ``resolve_reporting_manager``. That helper
reads the mapped ``reporting_manager_user_id`` column. A null result routes
the request to HR with no snapshotted approver. Active HR Admin users are
listed on the outbox event when any exist. An empty list still completes
the submission and still names the employee as a recipient.

An employee submission eight or more calendar days after the earliest
session is refused. The approved exception path is ``submit_hr_exception``:
an HR Admin, ``hr_exception_by``, and ``hr_exception_reason``. A second
submission of the same active session conflicts. Replaying the reservation
for an existing request is the balance service, which returns the cycle-1
rows and does not post them again.

HR exception and HR cancellation lock the acting user and read access
level 5 again after that lock, before a leave request is locked. The lock
stays until the caller commits. Manager and employee paths do not take it.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from utils.decimal_formatting import format_quantity

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation
import security
from models.leave_notification import nc_leave_outbox
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_cancellation,
    nc_leave_cancellation_day,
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
from services.leave.ledger import (
    LedgerPost,
    closed_bucket_carries_forward,
    post_transaction,
    releases_expire,
)
from services.leave.year_end_service import carry_released_quantity
from services.leave.calendar import (
    CalendarRuleError,
    assess_retroactive_window,
    expand_sessions,
    total_quantity,
)
from services.leave.identity import (
    resolve_active_employee,
    resolve_reporting_manager,
)
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR

_TYPE_CODES = frozenset({"EL"})
_REQUEST_STATUSES = frozenset({"pending", "approved", "rejected", "cancelled"})
_ACTIVE_SESSION = "uq_nc_leave_request_day_active_session"
_CANCELLATION_ONCE = "uq_nc_leave_cancellation_day_once"
_TEXT_LIMIT = 500
_ZERO = Decimal("0.0000")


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


@dataclass(frozen=True, slots=True)
class CancelledSession:
    """One session released or restored by a cancellation."""

    leave_request_day_id: uuid.UUID
    leave_cancellation_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class CancellationResult:
    """The cancellation and the request status after it was recorded."""

    leave_cancellation_id: uuid.UUID
    leave_request_code: uuid.UUID
    status: str
    actor_kind: str
    is_after_start: bool
    sessions: tuple[CancelledSession, ...]


@dataclass(frozen=True, slots=True)
class RequestSessionView:
    """One stored session on a request read."""

    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Decimal
    blocks_calendar: bool


@dataclass(frozen=True, slots=True)
class RequestHistoryItem:
    """One request header and its sessions."""

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    submitted_by_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Decimal
    submitted_at: datetime
    sessions: tuple[RequestSessionView, ...]


@dataclass(frozen=True, slots=True)
class RequestActionView:
    """One decision or submission action."""

    leave_request_action_id: uuid.UUID
    action_type: str
    actor_user_id: uuid.UUID
    actor_kind: str
    comment: str | None
    reason: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class RequestCancellationSessionView:
    """One session named by a cancellation."""

    leave_cancellation_day_id: uuid.UUID
    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Decimal


@dataclass(frozen=True, slots=True)
class RequestCancellationView:
    """One cancellation and the sessions it released or restored."""

    leave_cancellation_id: uuid.UUID
    requested_by_user_id: uuid.UUID
    actor_kind: str
    reason: str
    is_after_start: bool
    created_at: datetime
    sessions: tuple[RequestCancellationSessionView, ...]


@dataclass(frozen=True, slots=True)
class RequestDetail:
    """One owned request, with its sessions, actions, and cancellations."""

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    submitted_by_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Decimal
    submitted_at: datetime
    reason: str | None
    is_retroactive: bool
    is_hr_exception: bool
    hr_exception_reason: str | None
    decided_at: datetime | None
    sessions: tuple[RequestSessionView, ...]
    actions: tuple[RequestActionView, ...]
    cancellations: tuple[RequestCancellationView, ...]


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
    The reviewer row is locked and ``is_active`` is read again before this
    function reads the employee or reserves balance.
    """

    reviewer_user_id = _lock_active_reviewer(session, reviewer_user_id)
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


def cancel_request(
    session: Session,
    *,
    leave_request_code: uuid.UUID,
    actor_user_id: uuid.UUID,
    session_ids: list[uuid.UUID] | tuple[uuid.UUID, ...],
    reason: str,
    as_of: date | None = None,
) -> CancellationResult:
    """Cancel the caller's own pending or approved sessions.

    Pending sessions release the original reservation. Approved sessions
    restore used quantity on those allocations. An approved request can be
    cancelled by the employee only before ``start_date``; a pending request
    until its last day (once every date has passed it goes through HR). The header becomes ``cancelled`` only when every
    session of the request is cancelled.
    """

    selected = _session_ids(session_ids)
    stored_reason = _text(reason, required=True, label="reason")
    on = _as_of(as_of)
    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    employee = resolve_active_employee(session, actor_user_id)
    request = _request(session, leave_request_code)
    if request.job_code != employee.job_code:
        raise RequestForbidden("an employee can cancel only their own request")
    return _perform(
        session,
        request=request,
        actor_user_id=actor_user_id,
        actor_kind="employee",
        session_ids=selected,
        reason=stored_reason,
        on=on,
    )


def cancel_hr(
    session: Session,
    *,
    leave_request_code: uuid.UUID,
    actor_user_id: uuid.UUID,
    session_ids: list[uuid.UUID] | tuple[uuid.UUID, ...],
    reason: str,
    as_of: date | None = None,
) -> CancellationResult:
    """Cancel approved sessions as an active HR reviewer.

    ``is_after_start`` is true when ``as_of`` falls on or after the request
    start date. A manager assignment does not grant this path.
    ``accessLevel`` is not read. The reviewer row is locked and
    ``is_active`` is read again before the request row is locked.
    """

    selected = _session_ids(session_ids)
    stored_reason = _text(reason, required=True, label="reason")
    on = _as_of(as_of)
    actor_user_id = _lock_active_reviewer(session, actor_user_id)
    request = _request(session, leave_request_code)
    return _perform(
        session,
        request=request,
        actor_user_id=actor_user_id,
        actor_kind="hr",
        session_ids=selected,
        reason=stored_reason,
        on=on,
    )


def list_own_requests(
    session: Session,
    *,
    member_id: uuid.UUID,
    leave_year: int | None = None,
    status: str | None = None,
) -> tuple[RequestHistoryItem, ...]:
    """Return the caller's requests, oldest start date first.

    ``leave_year`` and ``status`` are optional. Neither filter is applied
    when it is omitted. Another employee's requests are not included.
    """

    employee = resolve_active_employee(session, member_id)
    year = _optional_year(leave_year)
    selected = _optional_status(status)
    statement = select(nc_leave_request).where(
        nc_leave_request.job_code == employee.job_code
    )
    if year is not None:
        statement = statement.where(nc_leave_request.leave_year == year)
    if selected is not None:
        statement = statement.where(nc_leave_request.status == selected)
    statement = statement.order_by(
        nc_leave_request.start_date,
        nc_leave_request.leave_request_code,
    )
    return _history_items(session, list(session.scalars(statement).all()))


def get_own_request(
    session: Session,
    *,
    member_id: uuid.UUID,
    leave_request_code: uuid.UUID,
) -> RequestDetail:
    """Return one request owned by the caller's active employee.

    A missing request and a request owned by another employee are both
    not found. The response does not say which of those two it was.
    """

    employee = resolve_active_employee(session, member_id)
    request = _request(session, leave_request_code)
    if request.job_code != employee.job_code:
        raise RequestNotFound("leave request does not exist")
    return _request_detail(session, request)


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
        raise RequestError("leave type must be EL")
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
    requester = session.get(nc_user, employee.user_id)
    is_hr_requester = (
        requester is not None
        and requester.deleted is False
        and requester.accessLevel == 5
    )

    if is_hr_requester:
        other_reviewers = tuple(
            reviewer_id
            for reviewer_id in reviewer_ids
            if reviewer_id != employee.user_id
        )
        if other_reviewers:
            reviewer_ids = other_reviewers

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
        "employee_name": _employee_name(employee),
        "type_code": request.type_code,
        "leave_year": request.leave_year,
        "start_date": request.start_date.isoformat(),
        "end_date": request.end_date.isoformat(),
        "total_quantity": format_quantity(quantity),
        "routed_to": routed_to,
        "assigned_approver_user_id": None
        if approver_id is None
        else str(approver_id),
        "recipient_user_ids": [str(value) for value in recipients],
    }
    if routed_to == "hr":
        payload["hr_admin_user_ids"] = [str(value) for value in reviewer_ids]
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
    """HR Admin recipients. The payload key is ``hr_admin_user_ids``."""

    return security.hr_admin_user_ids(session)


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


def _perform(
    session: Session,
    *,
    request: nc_leave_request,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    session_ids: tuple[uuid.UUID, ...],
    reason: str,
    on: date,
) -> CancellationResult:
    try:
        with session.begin_nested():
            return _apply_cancellation(
                session,
                request=request,
                actor_user_id=actor_user_id,
                actor_kind=actor_kind,
                session_ids=session_ids,
                reason=reason,
                on=on,
            )
    except IntegrityError as exc:
        if _is_cancellation_once(exc):
            raise RequestConflict("session is already cancelled") from exc
        raise


def _apply_cancellation(
    session: Session,
    *,
    request: nc_leave_request,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    session_ids: tuple[uuid.UUID, ...],
    reason: str,
    on: date,
) -> CancellationResult:
    locked = _lock_request(session, request.leave_request_code)
    opening_status = locked.status
    if opening_status not in ("pending", "approved"):
        raise RequestConflict("only a pending or approved request can be cancelled")
    after_start = on >= locked.start_date
    if actor_kind == "employee" and opening_status == "approved" and after_start:
        raise RequestForbidden(
            "an employee cannot cancel approved leave on or after the start date"
        )
    if actor_kind == "employee" and on > locked.end_date:
        # QA TC-032: leave whose dates have all passed is history. Withdrawing
        # it would silently rewrite the record, so it goes through HR instead.
        raise RequestForbidden(
            "an employee cannot cancel leave whose dates have already passed"
        )
    if actor_kind == "manager" and opening_status == "approved" and after_start:
        raise RequestForbidden(
            "a manager cannot cancel approved leave on or after the start date; ask HR"
        )
    if actor_kind == "hr" and opening_status != "approved":
        raise RequestConflict("HR cancellation applies to an approved request")
    is_after_start = after_start
    days = _request_days(session, locked.leave_request_code)
    selected = _selected_days(days, session_ids)
    _require_open_sessions(session, selected)
    allocations = _allocations(session, locked, selected)
    _require_session_coverage(selected, allocations)
    cancellation = nc_leave_cancellation(
        leave_request_code=locked.leave_request_code,
        requested_by_user_id=actor_user_id,
        actor_kind=actor_kind,
        reason=reason,
        is_after_start=is_after_start,
    )
    session.add(cancellation)
    session.flush()
    cancellation_days = _cancellation_days(session, cancellation, selected)
    _stop_blocking(session, selected)
    if _every_session_cancelled(session, locked.leave_request_code):
        _mark_cancelled(session, locked, opening_status)
    buckets = _lock_buckets(session, locked, allocations)
    _post_allocations(
        session,
        request=locked,
        allocations=allocations,
        days=selected,
        cancellation_days=cancellation_days,
        buckets=buckets,
        actor_user_id=actor_user_id,
        actor_kind=actor_kind,
        movement=(
            "reservation_release" if opening_status == "pending" else "restoration"
        ),
        reason=reason,
    )
    _cancellation_outbox(
        session,
        request=locked,
        cancellation=cancellation,
        days=list(cancellation_days.values()),
        actor_user_id=actor_user_id,
        actor_kind=actor_kind,
    )
    session.refresh(locked)
    return _cancellation_result(
        locked, cancellation, cancellation_days, selected, actor_kind, is_after_start
    )


def _request(session: Session, leave_request_code: uuid.UUID) -> nc_leave_request:
    if type(leave_request_code) is not uuid.UUID:
        raise RequestError("leave_request_code must be a UUID")
    request = session.get(nc_leave_request, leave_request_code)
    if request is None:
        raise RequestNotFound("leave request does not exist")
    return request


def _lock_request(session: Session, leave_request_code: uuid.UUID) -> nc_leave_request:
    statement = (
        select(nc_leave_request)
        .where(nc_leave_request.leave_request_code == leave_request_code)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    request = session.scalars(statement).one_or_none()
    if request is None:
        raise RequestNotFound("leave request does not exist")
    return request


def _request_days(
    session: Session, leave_request_code: uuid.UUID
) -> dict[uuid.UUID, nc_leave_request_day]:
    rows = session.scalars(
        select(nc_leave_request_day)
        .where(nc_leave_request_day.leave_request_code == leave_request_code)
        .execution_options(populate_existing=True)
    ).all()
    return {day.leave_request_day_id: day for day in rows}


def _selected_days(
    days: dict[uuid.UUID, nc_leave_request_day],
    session_ids: tuple[uuid.UUID, ...],
) -> dict[uuid.UUID, nc_leave_request_day]:
    selected: dict[uuid.UUID, nc_leave_request_day] = {}
    for day_id in session_ids:
        day = days.get(day_id)
        if day is None:
            raise RequestError("session does not belong to this request")
        selected[day_id] = day
    return selected


def _require_open_sessions(
    session: Session, days: dict[uuid.UUID, nc_leave_request_day]
) -> None:
    existing = set(
        session.scalars(
            select(nc_leave_cancellation_day.leave_request_day_id).where(
                nc_leave_cancellation_day.leave_request_day_id.in_(tuple(days))
            )
        ).all()
    )
    for day_id, day in days.items():
        if day_id in existing or day.blocks_calendar is not True:
            raise RequestConflict("session is already cancelled")


def _allocations(
    session: Session,
    request: nc_leave_request,
    days: dict[uuid.UUID, nc_leave_request_day],
) -> list[nc_leave_allocation]:
    return list(
        session.scalars(
            select(nc_leave_allocation).where(
                nc_leave_allocation.leave_request_day_id.in_(tuple(days)),
                nc_leave_allocation.reservation_cycle == request.reservation_cycle,
            )
        ).all()
    )


def _require_session_coverage(
    days: dict[uuid.UUID, nc_leave_request_day],
    allocations: list[nc_leave_allocation],
) -> None:
    """Require each selected session's current-cycle allocations to sum to its quantity.

    This runs before the cancellation rows and before any ledger post.
    """

    covered = {day_id: _ZERO for day_id in days}
    count = {day_id: 0 for day_id in days}
    for allocation in allocations:
        day_id = allocation.leave_request_day_id
        if day_id not in covered:
            raise RequestError("allocation does not belong to a selected session")
        count[day_id] += 1
        covered[day_id] += _quantity(allocation.quantity)
    for day_id, day in days.items():
        if count[day_id] == 0:
            raise RequestError("a request session has no allocation")
        if covered[day_id] != _quantity(day.quantity):
            raise RequestError("allocation quantities do not match the session")


def _cancellation_days(
    session: Session,
    cancellation: nc_leave_cancellation,
    days: dict[uuid.UUID, nc_leave_request_day],
) -> dict[uuid.UUID, nc_leave_cancellation_day]:
    stored: dict[uuid.UUID, nc_leave_cancellation_day] = {}
    for day in sorted(days.values(), key=lambda item: (item.leave_date, item.session)):
        row = nc_leave_cancellation_day(
            leave_cancellation_id=cancellation.leave_cancellation_id,
            leave_request_day_id=day.leave_request_day_id,
            quantity=day.quantity,
        )
        session.add(row)
        stored[day.leave_request_day_id] = row
    session.flush()
    return stored


def _stop_blocking(session: Session, days: dict[uuid.UUID, nc_leave_request_day]) -> None:
    session.execute(
        update(nc_leave_request_day)
        .where(nc_leave_request_day.leave_request_day_id.in_(tuple(days)))
        .values(blocks_calendar=False)
        .execution_options(synchronize_session="fetch")
    )


def _every_session_cancelled(session: Session, leave_request_code: uuid.UUID) -> bool:
    blocking = session.scalars(
        select(nc_leave_request_day.leave_request_day_id)
        .where(
            nc_leave_request_day.leave_request_code == leave_request_code,
            nc_leave_request_day.blocks_calendar.is_(True),
        )
        .limit(1)
    ).first()
    return blocking is None


def _mark_cancelled(
    session: Session, request: nc_leave_request, expected: str
) -> None:
    result = session.execute(
        update(nc_leave_request)
        .where(
            nc_leave_request.leave_request_code == request.leave_request_code,
            nc_leave_request.status == expected,
        )
        .values(status="cancelled")
        .execution_options(synchronize_session="fetch")
    )
    if result.rowcount != 1:
        raise RequestConflict("leave request status changed")
    session.refresh(request)


def _lock_buckets(
    session: Session,
    request: nc_leave_request,
    allocations: list[nc_leave_allocation],
) -> dict[uuid.UUID, nc_leave_balance_bucket]:
    statement = (
        select(nc_leave_balance)
        .where(
            nc_leave_balance.job_code == request.job_code,
            nc_leave_balance.type_code == request.type_code,
            nc_leave_balance.leave_year == request.leave_year,
        )
        .execution_options(populate_existing=True)
    )
    bucket_ids = {allocation.leave_balance_bucket_id for allocation in allocations}
    bucket_statement = (
        select(nc_leave_balance_bucket)
        .where(nc_leave_balance_bucket.leave_balance_bucket_id.in_(bucket_ids))
        .order_by(
            nc_leave_balance_bucket.credit_date,
            nc_leave_balance_bucket.leave_balance_bucket_id,
        )
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
        bucket_statement = bucket_statement.with_for_update()
    balance = session.scalars(statement).one_or_none()
    if balance is None:
        raise RequestError("leave balance does not exist")
    buckets = list(session.scalars(bucket_statement).all())
    if len(buckets) != len(bucket_ids):
        raise RequestError("reservation bucket does not exist")
    if any(bucket.leave_balance_id != balance.leave_balance_id for bucket in buckets):
        raise RequestError("reservation bucket belongs to a different balance")
    return {bucket.leave_balance_bucket_id: bucket for bucket in buckets}


def _post_allocations(
    session: Session,
    *,
    request: nc_leave_request,
    allocations: list[nc_leave_allocation],
    days: dict[uuid.UUID, nc_leave_request_day],
    cancellation_days: dict[uuid.UUID, nc_leave_cancellation_day],
    buckets: dict[uuid.UUID, nc_leave_balance_bucket],
    actor_user_id: uuid.UUID,
    actor_kind: str,
    movement: str,
    reason: str,
) -> None:
    ordered = sorted(
        allocations,
        key=lambda allocation: (
            buckets[allocation.leave_balance_bucket_id].credit_date,
            allocation.leave_balance_bucket_id,
            days[allocation.leave_request_day_id].leave_date,
            days[allocation.leave_request_day_id].session,
            allocation.leave_allocation_id,
        ),
    )
    for allocation in ordered:
        bucket = buckets[allocation.leave_balance_bucket_id]
        day = days[allocation.leave_request_day_id]
        cancellation_day = cancellation_days[day.leave_request_day_id]
        quantity = _quantity(allocation.quantity)
        posted = post_transaction(
            session,
            _movement(
                movement,
                quantity=quantity,
                expired=_expired(session, bucket, quantity),
                bucket_id=bucket.leave_balance_bucket_id,
                allocation_id=allocation.leave_allocation_id,
                cancellation_id=cancellation_day.leave_cancellation_id,
                cancellation_day_id=cancellation_day.leave_cancellation_day_id,
                request_code=request.leave_request_code,
                day_id=day.leave_request_day_id,
                actor_user_id=actor_user_id,
                actor_kind=actor_kind,
                reason=reason,
            ),
        )
        if closed_bucket_carries_forward(session, bucket):
            # Released after year-end on non-expiring EL: carry it into the open year.
            carry_released_quantity(session, bucket, quantity, posted.leave_transaction_id)


def _movement(
    movement: str,
    *,
    quantity: Decimal,
    expired: Decimal,
    bucket_id: uuid.UUID,
    allocation_id: uuid.UUID,
    cancellation_id: uuid.UUID,
    cancellation_day_id: uuid.UUID,
    request_code: uuid.UUID,
    day_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    reason: str,
) -> LedgerPost:
    """Build the release or restoration for one original allocation.

    The key names the cancellation and the allocation. A repeat of this
    cancellation therefore cannot post the movement again. The cancellation
    day unique key is what stops a second cancellation of the same session.
    """

    if movement == "reservation_release":
        return LedgerPost(
            entry_type="reservation_release",
            idempotency_key=f"release-reserved:{cancellation_id}:{allocation_id}",
            leave_balance_bucket_id=bucket_id,
            actor_kind=actor_kind,
            actor_user_id=actor_user_id,
            reserved_delta=-quantity,
            expired_delta=expired,
            reason=reason,
            leave_allocation_id=allocation_id,
            leave_request_code=request_code,
            leave_request_day_id=day_id,
            leave_cancellation_id=cancellation_id,
            leave_cancellation_day_id=cancellation_day_id,
        )
    return LedgerPost(
        entry_type="restoration",
        idempotency_key=f"restore-used:{cancellation_id}:{allocation_id}",
        leave_balance_bucket_id=bucket_id,
        actor_kind=actor_kind,
        actor_user_id=actor_user_id,
        used_delta=-quantity,
        expired_delta=expired,
        reason=reason,
        leave_allocation_id=allocation_id,
        leave_request_code=request_code,
        leave_request_day_id=day_id,
        leave_cancellation_id=cancellation_id,
        leave_cancellation_day_id=cancellation_day_id,
    )


def _expired(session: Session, bucket: nc_leave_balance_bucket, quantity: Decimal) -> Decimal:
    if not releases_expire(session, bucket):
        return _ZERO
    return quantity


def _cancellation_outbox(
    session: Session,
    *,
    request: nc_leave_request,
    cancellation: nc_leave_cancellation,
    days: list[nc_leave_cancellation_day],
    actor_user_id: uuid.UUID,
    actor_kind: str,
) -> None:
    employee = session.get(nc_EmployeeDetails, request.job_code)
    if employee is None:
        raise RequestError("employee does not exist")
    recipients, reviewers = _cancellation_recipients(session, request, employee)
    cancelled_dates = [day.leave_date for day in _cancelled_request_days(session, days)] or [
        request.start_date,
        request.end_date,
    ]
    payload = {
        "leave_request_code": str(request.leave_request_code),
        "leave_cancellation_id": str(cancellation.leave_cancellation_id),
        "job_code": str(request.job_code),
        "user_id": str(employee.user_id),
        "employee_name": _employee_name(employee),
        "type_code": request.type_code,
        "leave_year": request.leave_year,
        "start_date": min(cancelled_dates).isoformat(),
        "end_date": max(cancelled_dates).isoformat(),
        "quantity": format_quantity(sum((Decimal(str(day.quantity)) for day in days), Decimal("0"))),
        "status": request.status,
        "routed_to": request.routed_to,
        "assigned_approver_user_id": None
        if request.assigned_approver_user_id is None
        else str(request.assigned_approver_user_id),
        "actor_user_id": str(actor_user_id),
        "actor_kind": actor_kind,
        "is_after_start": cancellation.is_after_start,
        "session_ids": [str(day.leave_request_day_id) for day in days],
        "recipient_user_ids": [str(value) for value in recipients],
    }
    if reviewers is not None:
        payload["hr_admin_user_ids"] = [str(value) for value in reviewers]
    session.add(
        nc_leave_outbox(
            event_type="leave_cancelled",
            idempotency_key=f"leave_cancelled:{cancellation.leave_cancellation_id}",
            job_code=request.job_code,
            leave_request_code=request.leave_request_code,
            leave_cancellation_id=cancellation.leave_cancellation_id,
            payload=payload,
            status="pending",
        )
    )
    session.flush()


def _employee_name(employee: nc_EmployeeDetails) -> str:
    """The name shown in leave notifications (so a manager sees who it is)."""
    name = (employee.full_name or "").strip()
    if not name:
        name = " ".join(p for p in (employee.first_name, employee.last_name) if p).strip()
    return name or "An employee"


def _cancelled_request_days(session: Session, days) -> list[nc_leave_request_day]:
    """The request-day rows behind the cancelled sessions."""
    ids = [day.leave_request_day_id for day in days]
    return list(
        session.scalars(
            select(nc_leave_request_day).where(nc_leave_request_day.leave_request_day_id.in_(ids))
        )
    )


def _cancellation_recipients(
    session: Session,
    request: nc_leave_request,
    employee: nc_EmployeeDetails,
) -> tuple[tuple[uuid.UUID, ...], tuple[uuid.UUID, ...] | None]:
    """Notify the employee and either the snapshotted manager or active reviewers."""

    if request.routed_to == "hr":
        reviewers = _active_reviewer_ids(session)
        return _unique(employee.user_id, *reviewers), reviewers
    if request.assigned_approver_user_id is None:
        return (employee.user_id,), None
    return _unique(employee.user_id, request.assigned_approver_user_id), None


def _cancellation_result(
    request: nc_leave_request,
    cancellation: nc_leave_cancellation,
    cancellation_days: dict[uuid.UUID, nc_leave_cancellation_day],
    days: dict[uuid.UUID, nc_leave_request_day],
    actor_kind: str,
    is_after_start: bool,
) -> CancellationResult:
    ordered = sorted(days.values(), key=lambda day: (day.leave_date, day.session))
    return CancellationResult(
        leave_cancellation_id=cancellation.leave_cancellation_id,
        leave_request_code=request.leave_request_code,
        status=request.status,
        actor_kind=actor_kind,
        is_after_start=is_after_start,
        sessions=tuple(
            CancelledSession(
                leave_request_day_id=day.leave_request_day_id,
                leave_cancellation_day_id=cancellation_days[
                    day.leave_request_day_id
                ].leave_cancellation_day_id,
                leave_date=day.leave_date,
                session=day.session,
                quantity=day.quantity,
            )
            for day in ordered
        ),
    )


def _session_ids(values: object) -> tuple[uuid.UUID, ...]:
    if type(values) not in (list, tuple) or len(values) == 0:
        raise RequestError("at least one session is required")
    selected: list[uuid.UUID] = []
    for value in values:
        if type(value) is not uuid.UUID:
            raise RequestError("session id must be a UUID")
        if value in selected:
            raise RequestError("session id is duplicated")
        selected.append(value)
    return tuple(selected)


def _as_of(value: date | None) -> date:
    if value is None:
        return datetime.now(timezone.utc).date()
    if type(value) is not date:
        raise RequestError("as_of must be a date")
    return value


def _history_items(
    session: Session, rows: list[nc_leave_request]
) -> tuple[RequestHistoryItem, ...]:
    grouped = _sessions_by_request(session, rows)
    return tuple(
        RequestHistoryItem(
            leave_request_code=row.leave_request_code,
            job_code=row.job_code,
            type_code=row.type_code,
            leave_year=row.leave_year,
            status=row.status,
            routed_to=row.routed_to,
            assigned_approver_user_id=row.assigned_approver_user_id,
            submitted_by_user_id=row.submitted_by_user_id,
            start_date=row.start_date,
            end_date=row.end_date,
            total_quantity=row.total_quantity,
            submitted_at=row.submitted_at,
            sessions=grouped[row.leave_request_code],
        )
        for row in rows
    )


def _request_detail(session: Session, request: nc_leave_request) -> RequestDetail:
    sessions = _sessions_by_request(session, [request])[request.leave_request_code]
    actions = tuple(
        RequestActionView(
            leave_request_action_id=row.leave_request_action_id,
            action_type=row.action_type,
            actor_user_id=row.actor_user_id,
            actor_kind=row.actor_kind,
            comment=row.comment,
            reason=row.reason,
            created_at=row.created_at,
        )
        for row in session.scalars(
            select(nc_leave_request_action)
            .where(
                nc_leave_request_action.leave_request_code == request.leave_request_code
            )
            .order_by(
                nc_leave_request_action.created_at,
                nc_leave_request_action.leave_request_action_id,
            )
        ).all()
    )
    cancellations = _cancellation_views(session, request.leave_request_code)
    return RequestDetail(
        leave_request_code=request.leave_request_code,
        job_code=request.job_code,
        type_code=request.type_code,
        leave_year=request.leave_year,
        status=request.status,
        routed_to=request.routed_to,
        assigned_approver_user_id=request.assigned_approver_user_id,
        submitted_by_user_id=request.submitted_by_user_id,
        start_date=request.start_date,
        end_date=request.end_date,
        total_quantity=request.total_quantity,
        submitted_at=request.submitted_at,
        reason=request.reason,
        is_retroactive=request.is_retroactive,
        is_hr_exception=request.is_hr_exception,
        hr_exception_reason=request.hr_exception_reason,
        decided_at=request.decided_at,
        sessions=sessions,
        actions=actions,
        cancellations=cancellations,
    )


def _sessions_by_request(
    session: Session, rows: list[nc_leave_request]
) -> dict[uuid.UUID, tuple[RequestSessionView, ...]]:
    grouped: dict[uuid.UUID, list[RequestSessionView]] = {
        row.leave_request_code: [] for row in rows
    }
    if not grouped:
        return {}
    days = session.scalars(
        select(nc_leave_request_day)
        .where(nc_leave_request_day.leave_request_code.in_(tuple(grouped)))
        .order_by(
            nc_leave_request_day.leave_date,
            nc_leave_request_day.session,
            nc_leave_request_day.leave_request_day_id,
        )
    ).all()
    for day in days:
        grouped[day.leave_request_code].append(
            RequestSessionView(
                leave_request_day_id=day.leave_request_day_id,
                leave_date=day.leave_date,
                session=day.session,
                quantity=day.quantity,
                blocks_calendar=day.blocks_calendar,
            )
        )
    return {code: tuple(views) for code, views in grouped.items()}


def _cancellation_views(
    session: Session, leave_request_code: uuid.UUID
) -> tuple[RequestCancellationView, ...]:
    cancellations = session.scalars(
        select(nc_leave_cancellation)
        .where(nc_leave_cancellation.leave_request_code == leave_request_code)
        .order_by(
            nc_leave_cancellation.created_at,
            nc_leave_cancellation.leave_cancellation_id,
        )
    ).all()
    if not cancellations:
        return ()
    identifiers = tuple(row.leave_cancellation_id for row in cancellations)
    day_rows = session.execute(
        select(nc_leave_cancellation_day, nc_leave_request_day)
        .join(
            nc_leave_request_day,
            nc_leave_request_day.leave_request_day_id
            == nc_leave_cancellation_day.leave_request_day_id,
        )
        .where(nc_leave_cancellation_day.leave_cancellation_id.in_(identifiers))
        .order_by(
            nc_leave_request_day.leave_date,
            nc_leave_request_day.session,
            nc_leave_cancellation_day.leave_cancellation_day_id,
        )
    ).all()
    grouped: dict[uuid.UUID, list[RequestCancellationSessionView]] = {
        row.leave_cancellation_id: [] for row in cancellations
    }
    for cancellation_day, request_day in day_rows:
        grouped[cancellation_day.leave_cancellation_id].append(
            RequestCancellationSessionView(
                leave_cancellation_day_id=cancellation_day.leave_cancellation_day_id,
                leave_request_day_id=cancellation_day.leave_request_day_id,
                leave_date=request_day.leave_date,
                session=request_day.session,
                quantity=cancellation_day.quantity,
            )
        )
    return tuple(
        RequestCancellationView(
            leave_cancellation_id=row.leave_cancellation_id,
            requested_by_user_id=row.requested_by_user_id,
            actor_kind=row.actor_kind,
            reason=row.reason,
            is_after_start=row.is_after_start,
            created_at=row.created_at,
            sessions=tuple(grouped[row.leave_cancellation_id]),
        )
        for row in cancellations
    )


def _optional_year(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < MIN_LEAVE_YEAR or value > MAX_LEAVE_YEAR:
        raise RequestError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    return value


def _optional_status(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or value not in _REQUEST_STATUSES:
        raise RequestError("status must be pending, approved, rejected, or cancelled")
    return value


def _lock_active_reviewer(session: Session, user_id: uuid.UUID) -> uuid.UUID:
    """Lock the actor and accept only central HR Admin access."""

    return security.lock_hr_admin(
        session, _uuid(user_id, "actor_user_id"), RequestForbidden
    )


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise RequestError(f"{name} must be a UUID")
    return value


def _quantity(value: object) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value <= _ZERO:
        raise RequestError("allocation quantity must be a positive Decimal")
    return value


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _is_cancellation_once(exc: IntegrityError) -> bool:
    original = exc.orig
    diagnostic = getattr(original, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == _CANCELLATION_ONCE:
        return True
    return _CANCELLATION_ONCE in str(original)
