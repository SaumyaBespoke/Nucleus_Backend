"""Pending earned-leave encashment: tracking and HR Admin marking (no payroll).

Pending encashment is ``max(0, EL position - 60)`` (see ``services.leave.el_position``).
It is never stored, so leave use lowers it automatically and it cannot drift from the
ledger.

``mark_encashed`` is the only write. It records that an HR Admin has had some or all of
the pending days paid outside Nucleus:

* only an active HR Admin (the user row is locked and re-checked);
* the employee's EL balances are locked, the position is recomputed, and the request is
  refused (409) if the pending quantity the HR Admin saw has changed;
* the quantity must be positive, at most the pending quantity, and at most the days not
  held by pending leave requests;
* the days leave the balance through ``encashment`` ledger rows (``written_off_delta``),
  oldest credits first, keyed ``leave-encashment:{leave_encashment_id}:{bucket_id}``;
* one immutable ``nc_leave_encashment`` row records quantity, actor, time and the
  position and pending quantity before and after;
* ``request_key`` makes a repeat of the same request return the first result instead of
  encashing twice.

Nucleus calculates no payment, touches no payslip or payroll run, and does not assume a
payment happened beyond what the HR Admin records. The caller owns the transaction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import security
from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_encashment import nc_leave_encashment
from services.leave.balance_service import (
    _effective_available,
    _transactions,
    _transactions_by_bucket,
    validate_balance,
)
from services.leave.el_position import ElPosition, el_balances, el_position, position_from
from services.leave.ledger import LedgerPost, post_transaction
from services.leave.quantities import EL_MAX_BALANCE, round_half_up

_ZERO = Decimal("0.0000")
POLICY_NOTE = (
    "Nucleus tracks earned leave above the 60-day maximum as pending encashment. Under the "
    "HR policy it is encashed with the March salary and paid in the first week of April; "
    "payment is handled outside Nucleus."
)


class EncashmentError(ValueError):
    status_code = 422


class EncashmentForbidden(EncashmentError):
    status_code = 403


class EncashmentNotFound(EncashmentError):
    status_code = 404


class EncashmentConflict(EncashmentError):
    status_code = 409


@dataclass(frozen=True)
class EncashmentRecord:
    leave_encashment_id: uuid.UUID
    job_code: uuid.UUID
    quantity: Decimal
    position_before: Decimal
    pending_before: Decimal
    position_after: Decimal
    pending_after: Decimal
    actor_user_id: uuid.UUID
    actor_name: str | None
    note: str | None
    created_at: datetime


@dataclass(frozen=True)
class EncashmentSummary:
    job_code: uuid.UUID
    employee_name: str
    employee_code: int | None
    position: Decimal
    available: Decimal
    reserved: Decimal
    maximum: Decimal
    pending_encashment: Decimal
    encashable: Decimal
    encashed_total: Decimal
    history: tuple[EncashmentRecord, ...] = ()


@dataclass(frozen=True)
class EncashmentResult:
    status: str  # "posted" or "replayed"
    record: EncashmentRecord
    summary: EncashmentSummary


# --- reads ----------------------------------------------------------------------------------


def employee_name(employee: nc_EmployeeDetails) -> str:
    full = (employee.full_name or "").strip()
    if full:
        return full
    return " ".join(p for p in (employee.first_name, employee.last_name) if p) or "Employee"


def _active_employee(session: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    if type(job_code) is not uuid.UUID:
        raise EncashmentError("job_code must be a UUID")
    employee = session.get(nc_EmployeeDetails, job_code)
    if employee is None or employee.deleted is not False:
        raise EncashmentNotFound("employee does not exist")
    return employee


def _history(session: Session, job_code: uuid.UUID, limit: int = 50) -> tuple[EncashmentRecord, ...]:
    from models.user import nc_user

    rows = session.execute(
        select(nc_leave_encashment, nc_user.firstName, nc_user.lastName)
        .join(nc_user, nc_user.user_id == nc_leave_encashment.actor_user_id, isouter=True)
        .where(nc_leave_encashment.job_code == job_code)
        .order_by(nc_leave_encashment.created_at.desc(), nc_leave_encashment.leave_encashment_id)
        .limit(limit)
    ).all()
    return tuple(
        _record(row, " ".join(p for p in (first, last) if p) or None) for row, first, last in rows
    )


def _record(row: nc_leave_encashment, actor_name: str | None = None) -> EncashmentRecord:
    return EncashmentRecord(
        leave_encashment_id=row.leave_encashment_id,
        job_code=row.job_code,
        quantity=Decimal(row.quantity),
        position_before=Decimal(row.position_before),
        pending_before=Decimal(row.pending_before),
        position_after=Decimal(row.position_after),
        pending_after=Decimal(row.pending_after),
        actor_user_id=row.actor_user_id,
        actor_name=actor_name,
        note=row.note,
        created_at=row.created_at,
    )


def _encashed_total(session: Session, job_code: uuid.UUID) -> Decimal:
    total = session.scalar(
        select(func.coalesce(func.sum(nc_leave_encashment.quantity), 0)).where(
            nc_leave_encashment.job_code == job_code
        )
    )
    return round_half_up(Decimal(total))


def _summary(
    session: Session, employee: nc_EmployeeDetails, position: ElPosition, *, with_history: bool
) -> EncashmentSummary:
    return EncashmentSummary(
        job_code=employee.job_code,
        employee_name=employee_name(employee),
        employee_code=employee.employee_code,
        position=position.position,
        available=position.available,
        reserved=position.reserved,
        maximum=position.maximum,
        pending_encashment=position.pending_encashment,
        encashable=position.encashable,
        encashed_total=_encashed_total(session, employee.job_code),
        history=_history(session, employee.job_code) if with_history else (),
    )


def own_encashment(session: Session, job_code: uuid.UUID) -> EncashmentSummary:
    """The employee's own position, pending encashment and history (identity from the token)."""
    employee = _active_employee(session, job_code)
    return _summary(session, employee, el_position(session, job_code), with_history=True)


def employee_encashment(
    session: Session, *, actor_user_id: uuid.UUID, job_code: uuid.UUID
) -> EncashmentSummary:
    """One employee's encashment information, for an HR Admin."""
    security.lock_hr_admin(session, actor_user_id, EncashmentForbidden)
    employee = _active_employee(session, job_code)
    return _summary(session, employee, el_position(session, job_code), with_history=True)


def pending_encashments(
    session: Session, *, actor_user_id: uuid.UUID, include_settled: bool = False
) -> tuple[EncashmentSummary, ...]:
    """Active employees with pending encashment (and, optionally, with encashment history)."""
    security.lock_hr_admin(session, actor_user_id, EncashmentForbidden)
    totals = session.execute(
        select(
            nc_leave_balance.job_code,
            func.sum(nc_leave_balance.available_quantity + nc_leave_balance.reserved_quantity),
        )
        .join(nc_EmployeeDetails, nc_EmployeeDetails.job_code == nc_leave_balance.job_code)
        .where(nc_leave_balance.type_code == "EL", nc_EmployeeDetails.deleted == False)  # noqa: E712
        .group_by(nc_leave_balance.job_code)
    ).all()
    candidates = {job for job, total in totals if Decimal(total) > EL_MAX_BALANCE}
    if include_settled:
        candidates |= set(session.scalars(select(nc_leave_encashment.job_code).distinct()).all())
    rows = []
    for job_code in candidates:
        employee = session.get(nc_EmployeeDetails, job_code)
        if employee is None or employee.deleted is not False:
            continue
        rows.append(_summary(session, employee, el_position(session, job_code), with_history=False))
    rows.sort(key=lambda row: (-row.pending_encashment, row.employee_name))
    return tuple(rows)


# --- the HR Admin action -------------------------------------------------------------------------


def _quantity(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise EncashmentError("quantity must be a number of days")
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise EncashmentError("quantity must be a number of days") from exc
    if not amount.is_finite() or amount <= 0:
        raise EncashmentError("quantity must be greater than zero")
    if amount != amount.quantize(Decimal("0.0001")):
        raise EncashmentError("quantity has at most four decimal places")
    return round_half_up(amount)


def _request_key(value: object) -> str:
    if type(value) is not str or not value.strip() or len(value) > 150:
        raise EncashmentError("request_key must be a non-empty string of at most 150 characters")
    return value.strip()


def _by_request_key(session: Session, key: str) -> nc_leave_encashment | None:
    return session.scalars(
        select(nc_leave_encashment).where(nc_leave_encashment.request_key == key)
    ).one_or_none()


def _lock_buckets(session: Session, balance: nc_leave_balance) -> list[nc_leave_balance_bucket]:
    statement = (
        select(nc_leave_balance_bucket)
        .where(nc_leave_balance_bucket.leave_balance_id == balance.leave_balance_id)
        .order_by(nc_leave_balance_bucket.credit_date, nc_leave_balance_bucket.leave_balance_bucket_id)
        .execution_options(populate_existing=True)
    )
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update()
    return list(session.scalars(statement).all())


def mark_encashed(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    quantity: object,
    request_key: object,
    expected_pending: object | None = None,
    note: str | None = None,
) -> EncashmentResult:
    """Record that ``quantity`` pending days were encashed (paid outside Nucleus)."""
    security.lock_hr_admin(session, actor_user_id, EncashmentForbidden)
    amount = _quantity(quantity)
    key = _request_key(request_key)
    if note is not None and (type(note) is not str or len(note) > 500):
        raise EncashmentError("note must be at most 500 characters")
    employee = _active_employee(session, job_code)

    balances = el_balances(session, job_code, lock=True)
    previous = _by_request_key(session, key)
    if previous is not None:
        if previous.job_code != job_code or Decimal(previous.quantity) != amount:
            raise EncashmentConflict("this request key was already used for a different encashment")
        position = el_position(session, job_code)
        return EncashmentResult("replayed", _record(previous), _summary(session, employee, position, with_history=True))

    before = position_from(job_code, balances)
    if expected_pending is not None:
        if _quantity_or_zero(expected_pending) != before.pending_encashment:
            raise EncashmentConflict("pending encashment has changed; refresh and try again")
    if before.pending_encashment <= _ZERO:
        raise EncashmentConflict("there is no pending encashment for this employee")
    if amount > before.pending_encashment:
        raise EncashmentError("quantity is more than the pending encashment")
    if amount > before.available:
        raise EncashmentConflict(
            "some pending days are held by a pending leave request; decide it first"
        )

    encashment_id = uuid.uuid4()
    remaining = amount
    for balance in balances:
        if remaining <= _ZERO:
            break
        buckets = _lock_buckets(session, balance)
        validate_balance(session, balance)
        grouped = _transactions_by_bucket(_transactions(session, balance.leave_balance_id))
        for bucket in buckets:
            if remaining <= _ZERO:
                break
            free = _effective_available(bucket, grouped.get(bucket.leave_balance_bucket_id, ()))
            if free <= _ZERO:
                continue
            take = free if free < remaining else remaining
            post_transaction(
                session,
                LedgerPost(
                    entry_type="encashment",
                    idempotency_key=f"leave-encashment:{encashment_id}:{bucket.leave_balance_bucket_id}",
                    leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                    actor_kind="hr",
                    actor_user_id=actor_user_id,
                    written_off_delta=take,
                    reason=f"Pending encashment marked as encashed ({encashment_id})",
                ),
            )
            remaining -= take
        session.flush()
        validate_balance(session, balance)
    if remaining != _ZERO:
        raise EncashmentConflict("the balance changed while encashing; refresh and try again")

    after = position_from(job_code, el_balances(session, job_code, lock=True))
    row = nc_leave_encashment(
        leave_encashment_id=encashment_id,
        job_code=job_code,
        type_code="EL",
        quantity=amount,
        position_before=before.position,
        pending_before=before.pending_encashment,
        position_after=after.position,
        pending_after=after.pending_encashment,
        maximum_balance=EL_MAX_BALANCE,
        actor_user_id=actor_user_id,
        request_key=key,
        note=note.strip() if note else None,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        raise EncashmentConflict("this encashment was already recorded") from exc
    session.refresh(row)
    return EncashmentResult("posted", _record(row), _summary(session, employee, after, with_history=True))


def _quantity_or_zero(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise EncashmentError("expected_pending must be a number of days") from exc
    if not amount.is_finite() or amount < 0:
        raise EncashmentError("expected_pending must be zero or more")
    return round_half_up(amount)
