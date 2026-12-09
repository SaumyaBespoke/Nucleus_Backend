"""Leave approval, rejection, and HR reversal of an approval.

A decision runs in one savepoint. The caller owns the surrounding
transaction. This module does not commit or roll that transaction back,
and it does not insert ``nc_notification``.

The conditional status update lets one decision win. A later approve or
reject sees the persisted status and posts nothing. HR reversal applies
only to an approved request. It appends ``hr_reverse`` and restores the
original allocations. A rejection is not reopened.

Usage, release, and restoration stay on the allocation's original bucket.
``expiry_processed_at`` decides whether released or restored quantity
expires instead of becoming available. For a type that carries everything
forward (Earned Leave, no expiry) it is carried into the first open leave year
instead (``year_end_service.carry_released_quantity``).

An HR decision or reversal locks the acting user and reads access level 5
again after that lock, before the leave request is locked. The lock stays
until the caller commits. A manager decision does not take it. Manager
authority is the snapshotted reporting manager, not an access level.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from services.leave.identity import resolve_reporting_manager
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation
import security
from models.leave_notification import nc_leave_outbox
from models.leave_request import (
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from services.leave.ledger import (
    LedgerPost,
    closed_bucket_carries_forward,
    post_transaction,
    releases_expire,
)
from services.leave.year_end_service import carry_released_quantity

_ZERO = Decimal("0.0000")
_TEXT_LIMIT = 500
_DECISIONS = frozenset({"approve", "reject"})
_ACTORS = frozenset({"manager", "hr"})
_REQUEST_STATUSES = frozenset({"pending", "approved", "rejected", "cancelled"})


class DecisionError(ValueError):
    """The decision was refused before it changed the request."""

    status_code = 422


class DecisionNotFound(DecisionError):
    """The leave request does not exist."""

    status_code = 404


class DecisionForbidden(DecisionError):
    """The actor cannot decide this request."""

    status_code = 403


class DecisionConflict(DecisionError):
    """The request is not in the state this operation can change."""

    status_code = 409


@dataclass(frozen=True, slots=True)
class DecisionResult:
    """The persisted request after a decision attempt.

    ``applied`` is true only when this call changed the status. A false
    result is the current row and means another decision already won.
    """

    leave_request_code: uuid.UUID
    status: str
    applied: bool
    actor_kind: str | None
    action_type: str | None
    decided_at: datetime | None
    leave_request_action_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class ApprovalSession:
    """One session on an approval-queue request."""

    leave_request_day_id: uuid.UUID
    leave_date: date
    session: str
    quantity: Decimal
    blocks_calendar: bool


@dataclass(frozen=True, slots=True)
class ApprovalItem:
    """One request whose snapshotted approver is the caller."""

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Decimal
    submitted_at: datetime
    sessions: tuple[ApprovalSession, ...]
    # Who asked and why, so an approver can decide without opening records.
    employee_name: str | None = None
    reason: str | None = None


def decide(
    session: Session,
    *,
    leave_request_code: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    decision: str,
    comment: str | None = None,
    reason: str | None = None,
) -> DecisionResult:
    """Approve or reject a pending request as the assigned manager or as HR.

    ``actor_kind`` ``manager`` must be the snapshotted approver of a
    manager-routed request. ``actor_kind`` ``hr`` must be an active
    reviewer and may decide either route. A request that is no longer
    pending is returned unchanged.
    """

    actor_kind = _actor_kind(actor_kind)
    decision = _decision(decision)
    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    request = _request(session, leave_request_code)
    stored_comment = _optional_text(comment, "comment")
    if decision == "reject":
        stored_reason = _required_text(reason, "reason")
    else:
        stored_reason = _optional_text(reason, "reason")
    _authorize(
        session,
        request,
        actor_user_id,
        actor_kind,
        decision=decision,
        reason=stored_reason,
    )
    with session.begin_nested():
        return _apply_pending(
            session,
            request=request,
            actor_user_id=actor_user_id,
            actor_kind=actor_kind,
            decision=decision,
            comment=stored_comment,
            reason=stored_reason,
        )


def reverse_approval(
    session: Session,
    *,
    leave_request_code: uuid.UUID,
    actor_user_id: uuid.UUID,
    reason: str,
) -> DecisionResult:
    """Reverse an approval into a rejection.

    The caller must be an active HR reviewer. The original approval action
    stays. A request that is not approved is refused.
    """

    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    stored_reason = _required_text(reason, "reason")
    request = _request(session, leave_request_code)
    _lock_active_reviewer(session, actor_user_id)
    with session.begin_nested():
        return _apply_reversal(
            session,
            request=request,
            actor_user_id=actor_user_id,
            reason=stored_reason,
        )


def list_approvals(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    status: str | None = None,
) -> tuple[ApprovalItem, ...]:
    """Return requests snapshotted to ``actor_user_id``.

    The default status is ``pending``. The current reporting manager is
    not consulted. A caller with no matching rows receives an empty tuple.
    """

    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    selected = "pending" if status is None else _request_status(status)
    rows = list(
        session.scalars(
            select(nc_leave_request)
            .where(
                nc_leave_request.assigned_approver_user_id == actor_user_id,
                nc_leave_request.status == selected,
            )
            .order_by(
                nc_leave_request.start_date,
                nc_leave_request.leave_request_code,
            )
        ).all()
    )
    return _approval_items(session, rows)


def _apply_pending(
    session: Session,
    *,
    request: nc_leave_request,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    decision: str,
    comment: str | None,
    reason: str | None,
) -> DecisionResult:
    locked = _lock_request(session, request.leave_request_code)
    if locked.status != "pending":
        return _unchanged(locked)
    new_status = "approved" if decision == "approve" else "rejected"
    decided_at = _now()
    if _claim(session, locked, expected="pending", status=new_status, decided_at=decided_at) == 0:
        session.refresh(locked)
        return _unchanged(locked)
    session.refresh(locked)
    if new_status == "rejected":
        _unblock(session, locked)
    action = _action(
        session,
        request=locked,
        action_type=decision,
        actor_user_id=actor_user_id,
        actor_kind=actor_kind,
        comment=comment,
        reason=reason,
    )
    _post_allocations(
        session,
        request=locked,
        action=action,
        actor_user_id=actor_user_id,
        actor_kind=actor_kind,
        movement="usage" if decision == "approve" else "reservation_release",
        reason=reason,
    )
    _outbox(
        session,
        request=locked,
        action=action,
        actor_user_id=actor_user_id,
        actor_kind=actor_kind,
    )
    session.refresh(locked)
    return _changed(locked, actor_kind=actor_kind, action=action)


def _apply_reversal(
    session: Session,
    *,
    request: nc_leave_request,
    actor_user_id: uuid.UUID,
    reason: str,
) -> DecisionResult:
    locked = _lock_request(session, request.leave_request_code)
    if locked.status != "approved":
        raise DecisionConflict("only an approved request can be reversed")
    decided_at = _now()
    if _claim(session, locked, expected="approved", status="rejected", decided_at=decided_at) == 0:
        session.refresh(locked)
        raise DecisionConflict("only an approved request can be reversed")
    session.refresh(locked)
    _unblock(session, locked)
    action = _action(
        session,
        request=locked,
        action_type="hr_reverse",
        actor_user_id=actor_user_id,
        actor_kind="hr",
        comment=None,
        reason=reason,
    )
    _post_allocations(
        session,
        request=locked,
        action=action,
        actor_user_id=actor_user_id,
        actor_kind="hr",
        movement="restoration",
        reason=reason,
    )
    _outbox(
        session,
        request=locked,
        action=action,
        actor_user_id=actor_user_id,
        actor_kind="hr",
    )
    session.refresh(locked)
    return _changed(locked, actor_kind="hr", action=action)


def _post_allocations(
    session: Session,
    *,
    request: nc_leave_request,
    action: nc_leave_request_action,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    movement: str,
    reason: str | None,
) -> None:
    days = {
        day.leave_request_day_id: day
        for day in session.scalars(
            select(nc_leave_request_day).where(
                nc_leave_request_day.leave_request_code == request.leave_request_code
            )
        ).all()
    }
    if not days:
        raise DecisionError("leave request has no sessions")
    allocations = list(
        session.scalars(
            select(nc_leave_allocation).where(
                nc_leave_allocation.leave_request_day_id.in_(tuple(days)),
                nc_leave_allocation.reservation_cycle == request.reservation_cycle,
            )
        ).all()
    )
    _require_session_coverage(days, allocations)
    buckets = _lock_buckets(session, request, allocations)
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
        quantity = _quantity(allocation.quantity)
        posted = post_transaction(
            session,
            _movement(
                movement,
                quantity=quantity,
                expired=_expired(session, bucket, quantity, movement),
                bucket_id=bucket.leave_balance_bucket_id,
                allocation_id=allocation.leave_allocation_id,
                action_id=action.leave_request_action_id,
                request_code=request.leave_request_code,
                day_id=day.leave_request_day_id,
                actor_user_id=actor_user_id,
                actor_kind=actor_kind,
                reason=reason,
            ),
        )
        if movement != "usage" and closed_bucket_carries_forward(session, bucket):
            # Released after year-end on non-expiring EL: carry it into the open year.
            carry_released_quantity(session, bucket, quantity, posted.leave_transaction_id)


def _movement(
    movement: str,
    *,
    quantity: Decimal,
    expired: Decimal,
    bucket_id: uuid.UUID,
    allocation_id: uuid.UUID,
    action_id: uuid.UUID,
    request_code: uuid.UUID,
    day_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    reason: str | None,
) -> LedgerPost:
    if movement == "usage":
        return LedgerPost(
            entry_type="usage",
            idempotency_key=f"usage:{allocation_id}",
            leave_balance_bucket_id=bucket_id,
            actor_kind=actor_kind,
            actor_user_id=actor_user_id,
            reserved_delta=-quantity,
            used_delta=quantity,
            leave_allocation_id=allocation_id,
            leave_request_action_id=action_id,
            leave_request_code=request_code,
            leave_request_day_id=day_id,
            reason=reason,
        )
    if movement == "reservation_release":
        return LedgerPost(
            entry_type="reservation_release",
            idempotency_key=f"release-reserved:{allocation_id}",
            leave_balance_bucket_id=bucket_id,
            actor_kind=actor_kind,
            actor_user_id=actor_user_id,
            reserved_delta=-quantity,
            expired_delta=expired,
            leave_allocation_id=allocation_id,
            leave_request_action_id=action_id,
            leave_request_code=request_code,
            leave_request_day_id=day_id,
            reason=reason,
        )
    return LedgerPost(
        entry_type="restoration",
        idempotency_key=f"restore-used:{allocation_id}",
        leave_balance_bucket_id=bucket_id,
        actor_kind=actor_kind,
        actor_user_id=actor_user_id,
        used_delta=-quantity,
        expired_delta=expired,
        leave_allocation_id=allocation_id,
        leave_request_action_id=action_id,
        leave_request_code=request_code,
        leave_request_day_id=day_id,
        reason=reason,
    )


def _require_session_coverage(
    days: dict[uuid.UUID, nc_leave_request_day],
    allocations: list[nc_leave_allocation],
) -> None:
    """Require each session's current-cycle allocations to sum to its quantity.

    This runs before any ledger post. A missing session, a short total, or a
    total above the session quantity is refused.
    """

    covered = {day_id: _ZERO for day_id in days}
    count = {day_id: 0 for day_id in days}
    for allocation in allocations:
        day_id = allocation.leave_request_day_id
        if day_id not in covered:
            raise DecisionError("allocation does not belong to a request session")
        count[day_id] += 1
        covered[day_id] += _quantity(allocation.quantity)
    for day_id, day in days.items():
        if count[day_id] == 0:
            raise DecisionError("a request session has no allocation")
        if covered[day_id] != _quantity(day.quantity):
            raise DecisionError("allocation quantities do not match the session")


def _expired(session: Session, bucket: nc_leave_balance_bucket, quantity: Decimal, movement: str) -> Decimal:
    if movement == "usage" or not releases_expire(session, bucket):
        return _ZERO
    return quantity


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
        raise DecisionError("leave balance does not exist")
    buckets = list(session.scalars(bucket_statement).all())
    if len(buckets) != len(bucket_ids):
        raise DecisionError("reservation bucket does not exist")
    if any(bucket.leave_balance_id != balance.leave_balance_id for bucket in buckets):
        raise DecisionError("reservation bucket belongs to a different balance")
    return {bucket.leave_balance_bucket_id: bucket for bucket in buckets}


def _outbox(
    session: Session,
    *,
    request: nc_leave_request,
    action: nc_leave_request_action,
    actor_user_id: uuid.UUID,
    actor_kind: str,
) -> None:
    employee = session.get(nc_EmployeeDetails, request.job_code)
    if employee is None:
        raise DecisionError("employee does not exist")
    event_type, idempotency_key = _event(request, action)
    recipients, reviewers = _recipients(session, request, employee, action)
    payload = {
        "leave_request_code": str(request.leave_request_code),
        "job_code": str(request.job_code),
        "user_id": str(employee.user_id),
        "type_code": request.type_code,
        "leave_year": request.leave_year,
        "status": request.status,
        "routed_to": request.routed_to,
        "assigned_approver_user_id": None
        if request.assigned_approver_user_id is None
        else str(request.assigned_approver_user_id),
        "actor_user_id": str(actor_user_id),
        "actor_kind": actor_kind,
        "action_type": action.action_type,
        "leave_request_action_id": str(action.leave_request_action_id),
        "recipient_user_ids": [str(value) for value in recipients],
    }
    if reviewers is not None:
        payload["hr_admin_user_ids"] = [str(value) for value in reviewers]
    session.add(
        nc_leave_outbox(
            event_type=event_type,
            idempotency_key=idempotency_key,
            job_code=request.job_code,
            leave_request_code=request.leave_request_code,
            payload=payload,
            status="pending",
        )
    )
    session.flush()


def _event(
    request: nc_leave_request, action: nc_leave_request_action
) -> tuple[str, str]:
    if action.action_type == "hr_reverse":
        return (
            "leave_hr_override",
            f"leave_hr_override:{action.leave_request_action_id}",
        )
    if action.action_type == "approve":
        return ("leave_approved", f"leave_approved:{request.leave_request_code}")
    return ("leave_rejected", f"leave_rejected:{request.leave_request_code}")


def _recipients(
    session: Session,
    request: nc_leave_request,
    employee: nc_EmployeeDetails,
    action: nc_leave_request_action,
) -> tuple[tuple[uuid.UUID, ...], tuple[uuid.UUID, ...] | None]:
    """Return recipient user ids and, when HR reviewers are notified, that list.

    Approval notifies reviewers only when HR approves an HR-routed request.
    Rejection notifies them whenever HR is the actor. Reversal notifies the
    employee and the snapshotted manager.
    """

    if action.action_type == "hr_reverse":
        values = [employee.user_id]
        if request.assigned_approver_user_id is not None:
            values.append(request.assigned_approver_user_id)
        return _unique(*values), None
    notify_reviewers = action.actor_kind == "hr" and (
        action.action_type == "reject" or request.routed_to == "hr"
    )
    if not notify_reviewers:
        return (employee.user_id,), None
    reviewers = _active_reviewer_ids(session)
    return _unique(employee.user_id, *reviewers), reviewers


def _action(
    session: Session,
    *,
    request: nc_leave_request,
    action_type: str,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    comment: str | None,
    reason: str | None,
) -> nc_leave_request_action:
    action = nc_leave_request_action(
        leave_request_code=request.leave_request_code,
        action_type=action_type,
        actor_user_id=actor_user_id,
        actor_kind=actor_kind,
        comment=comment,
        reason=reason,
    )
    session.add(action)
    session.flush()
    return action


def _claim(
    session: Session,
    request: nc_leave_request,
    *,
    expected: str,
    status: str,
    decided_at: datetime,
) -> int:
    result = session.execute(
        update(nc_leave_request)
        .where(
            nc_leave_request.leave_request_code == request.leave_request_code,
            nc_leave_request.status == expected,
        )
        .values(status=status, decided_at=decided_at)
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount


def _unblock(session: Session, request: nc_leave_request) -> None:
    session.execute(
        update(nc_leave_request_day)
        .where(nc_leave_request_day.leave_request_code == request.leave_request_code)
        .values(blocks_calendar=False)
        .execution_options(synchronize_session="fetch")
    )


def _authorize(
    session: Session,
    request: nc_leave_request,
    actor_user_id: uuid.UUID,
    actor_kind: str,
    *,
    decision: str,
    reason: str | None,
) -> None:
    if actor_kind == "hr":
        _lock_active_reviewer(session, actor_user_id)

        if request.routed_to != "hr":
            raise DecisionForbidden(
                "HR can decide only requests routed to HR"
            )

        owner = session.scalars(
            select(nc_EmployeeDetails).where(
                nc_EmployeeDetails.job_code == request.job_code,
                nc_EmployeeDetails.deleted.is_(False),
            )
        ).one_or_none()

        owner_user = (
            session.get(nc_user, owner.user_id)
            if owner is not None
            else None
        )
        owner_is_active_hr = (
            owner_user is not None
            and owner_user.deleted is False
            and owner_user.accessLevel == 5
        )

        if owner_is_active_hr and owner.user_id == actor_user_id:
            if decision != "approve":
                raise DecisionForbidden(
                    "HR self-approval fallback cannot be used to reject one's own request"
                )

            if resolve_reporting_manager(owner) is not None:
                raise DecisionForbidden(
                    "an HR Admin with a reporting manager cannot approve their own request"
                )

            other_reviewers = tuple(
                reviewer_id
                for reviewer_id in security.hr_admin_user_ids(session)
                if reviewer_id != actor_user_id
            )
            if other_reviewers:
                raise DecisionForbidden(
                    "another active HR Admin must approve this request"
                )

            if not reason:
                raise DecisionForbidden(
                    "a reason is required for exceptional HR self-approval"
                )
        return

    if request.routed_to != "manager":
        raise DecisionForbidden("a manager cannot decide a request routed to HR")
    if request.assigned_approver_user_id != actor_user_id:
        raise DecisionForbidden("actor is not the assigned approver")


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
        raise DecisionNotFound("leave request does not exist")
    return request


def _request(session: Session, leave_request_code: uuid.UUID) -> nc_leave_request:
    if type(leave_request_code) is not uuid.UUID:
        raise DecisionError("leave_request_code must be a UUID")
    request = session.get(nc_leave_request, leave_request_code)
    if request is None:
        raise DecisionNotFound("leave request does not exist")
    return request


def _active_reviewer_ids(session: Session) -> tuple[uuid.UUID, ...]:
    """HR Admin recipients. The payload key is ``hr_admin_user_ids``."""

    return security.hr_admin_user_ids(session)


def _changed(
    request: nc_leave_request,
    *,
    actor_kind: str,
    action: nc_leave_request_action,
) -> DecisionResult:
    return DecisionResult(
        leave_request_code=request.leave_request_code,
        status=request.status,
        applied=True,
        actor_kind=actor_kind,
        action_type=action.action_type,
        decided_at=request.decided_at,
        leave_request_action_id=action.leave_request_action_id,
    )


def _unchanged(request: nc_leave_request) -> DecisionResult:
    return DecisionResult(
        leave_request_code=request.leave_request_code,
        status=request.status,
        applied=False,
        actor_kind=None,
        action_type=None,
        decided_at=request.decided_at,
        leave_request_action_id=None,
    )


def _approval_items(
    session: Session, rows: list[nc_leave_request]
) -> tuple[ApprovalItem, ...]:
    grouped: dict[uuid.UUID, list[ApprovalSession]] = {
        row.leave_request_code: [] for row in rows
    }
    if grouped:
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
                ApprovalSession(
                    leave_request_day_id=day.leave_request_day_id,
                    leave_date=day.leave_date,
                    session=day.session,
                    quantity=day.quantity,
                    blocks_calendar=day.blocks_calendar,
                )
            )
    names: dict[uuid.UUID, str] = {}
    if rows:
        for employee in session.scalars(
            select(nc_EmployeeDetails).where(
                nc_EmployeeDetails.job_code.in_({row.job_code for row in rows})
            )
        ):
            name = employee.full_name or " ".join(
                part for part in (employee.first_name, employee.last_name) if part
            )
            if name:
                names[employee.job_code] = name
    return tuple(
        ApprovalItem(
            leave_request_code=row.leave_request_code,
            job_code=row.job_code,
            type_code=row.type_code,
            leave_year=row.leave_year,
            status=row.status,
            routed_to=row.routed_to,
            assigned_approver_user_id=row.assigned_approver_user_id,
            start_date=row.start_date,
            end_date=row.end_date,
            total_quantity=row.total_quantity,
            submitted_at=row.submitted_at,
            sessions=tuple(grouped[row.leave_request_code]),
            employee_name=names.get(row.job_code),
            reason=row.reason,
        )
        for row in rows
    )


def _request_status(value: object) -> str:
    if type(value) is not str or value not in _REQUEST_STATUSES:
        raise DecisionError("status must be pending, approved, rejected, or cancelled")
    return value


def _actor_kind(value: object) -> str:
    if type(value) is not str or value not in _ACTORS:
        raise DecisionError("actor_kind must be manager or hr")
    return value


def _decision(value: object) -> str:
    if type(value) is not str or value not in _DECISIONS:
        raise DecisionError("decision must be approve or reject")
    return value


def _lock_active_reviewer(session: Session, user_id: uuid.UUID) -> uuid.UUID:
    """Lock the actor and accept only central HR Admin access."""

    return security.lock_hr_admin(
        session, _uuid(user_id, "actor_user_id"), DecisionForbidden
    )


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise DecisionError(f"{name} must be a UUID")
    return value


def _quantity(value: object) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value <= _ZERO:
        raise DecisionError("allocation quantity must be a positive Decimal")
    return value


def _optional_text(value: object, label: str) -> str | None:
    if value is None:
        return None
    if type(value) is not str:
        raise DecisionError(f"{label} must be a string")
    cleaned = value.strip()
    if cleaned == "":
        return None
    if len(cleaned) > _TEXT_LIMIT:
        raise DecisionError(f"{label} must be at most {_TEXT_LIMIT} characters")
    return cleaned


def _required_text(value: object, label: str) -> str:
    cleaned = _optional_text(value, label)
    if cleaned is None:
        raise DecisionError(f"{label} is required")
    return cleaned


def _unique(*values: uuid.UUID) -> tuple[uuid.UUID, ...]:
    ordered: list[uuid.UUID] = []
    for value in values:
        if value not in ordered:
            ordered.append(value)
    return tuple(ordered)


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _now() -> datetime:
    return datetime.now(timezone.utc)
