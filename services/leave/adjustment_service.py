"""Audited HR balance adjustments.

A positive adjustment inserts one ``hr_adjustment`` bucket and its opening
credit. A negative adjustment writes off available quantity on a named
bucket. Reserved and used quantities are not reduced. The write-off is
refused when it exceeds the effective available quantity, which is the
opening credit net of reversals minus the consumed components.

Both movements use ``hr-adjustment:{token}``. A repeat of the same
adjustment does not post again.

The caller owns the transaction. This module does not commit or roll it
back. The acting reviewer's membership row is locked and rechecked before
the snapshot. The snapshot is then locked before its buckets, in FIFO order.
"""

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_hr_reviewer
from models.leave_policy import nc_leave_policy, nc_leave_type
from services.leave.balance_service import (
    BalanceConsistencyError,
    _effective_available,
    _transactions,
    _transactions_by_bucket,
    validate_balance,
)
from services.leave.ledger import LedgerConflict, LedgerError, LedgerPost, post_transaction
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR

_ZERO = Decimal("0.0000")
_FOUR_PLACES = Decimal("0.0001")
_TYPES = frozenset({"CL", "SL", "EL"})
_KEY_PREFIX = "hr-adjustment:"


class AdjustmentError(ValueError):
    """The adjustment was refused."""

    status_code = 422


class AdjustmentForbidden(AdjustmentError):
    """The caller is not an active HR reviewer."""

    status_code = 403


class AdjustmentNotFound(AdjustmentError):
    """The employee, balance, or bucket does not exist."""

    status_code = 404


class AdjustmentConflict(AdjustmentError):
    """The idempotency key is already used by a different adjustment."""

    status_code = 409


@dataclass(frozen=True, slots=True)
class AdjustmentResult:
    """The bucket and ledger row for one adjustment.

    ``posted`` means this call inserted the ledger row. ``replayed`` means
    that key was already stored.
    """

    status: str
    leave_balance_bucket_id: uuid.UUID
    leave_transaction_id: uuid.UUID
    quantity: Decimal


def adjust_balance(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    quantity: Decimal,
    reason: str,
    token: str,
    leave_balance_bucket_id: uuid.UUID | None = None,
    credit_date: date | None = None,
) -> AdjustmentResult:
    """Post a signed HR adjustment for one employee, type, and leave year.

    A positive ``quantity`` creates a bucket dated ``credit_date``. A
    negative ``quantity`` writes off that amount on ``leave_balance_bucket_id``.
    """

    actor_user_id = _lock_active_reviewer(session, actor_user_id)
    job_code = _uuid(job_code, "job_code")
    type_code = _type_code(type_code)
    leave_year = _year(leave_year)
    amount = _quantity(quantity)
    stored_reason = _reason(reason)
    key = _key(token)
    _employee(session, job_code)
    try:
        with session.begin_nested():
            if amount > _ZERO:
                return _credit(
                    session,
                    actor_user_id=actor_user_id,
                    job_code=job_code,
                    type_code=type_code,
                    leave_year=leave_year,
                    quantity=amount,
                    reason=stored_reason,
                    key=key,
                    bucket_id=leave_balance_bucket_id,
                    credit_date=credit_date,
                )
            return _write_off(
                session,
                actor_user_id=actor_user_id,
                job_code=job_code,
                type_code=type_code,
                leave_year=leave_year,
                quantity=-amount,
                reason=stored_reason,
                key=key,
                bucket_id=leave_balance_bucket_id,
            )
    except BalanceConsistencyError as exc:
        raise AdjustmentError(str(exc)) from exc
    except LedgerConflict as exc:
        raise AdjustmentConflict(str(exc)) from exc
    except LedgerError as exc:
        raise AdjustmentError(str(exc)) from exc


def _credit(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    quantity: Decimal,
    reason: str,
    key: str,
    bucket_id: uuid.UUID | None,
    credit_date: date | None,
) -> AdjustmentResult:
    if bucket_id is not None:
        raise AdjustmentError("a positive adjustment does not name a bucket")
    credited_on = _credit_date(credit_date, leave_year)
    balance = _lock_snapshot(
        session, job_code, type_code, leave_year, create=True
    )
    _lock_buckets(session, balance)
    validate_balance(session, balance)
    existing = _bucket_by_key(session, key)
    if existing is not None:
        _require_same_credit(existing, balance, quantity, credited_on)
    else:
        existing = _insert_bucket(
            session,
            balance=balance,
            credit_date=credited_on,
            quantity=quantity,
            key=key,
        )
    before = _movement(session, key)
    posted = post_transaction(
        session,
        LedgerPost(
            entry_type="hr_adjustment",
            idempotency_key=key,
            leave_balance_bucket_id=existing.leave_balance_bucket_id,
            actor_kind="hr",
            actor_user_id=actor_user_id,
            credited_delta=quantity,
            reason=reason,
        ),
    )
    session.flush()
    validate_balance(session, balance)
    return AdjustmentResult(
        status="replayed" if before is not None else "posted",
        leave_balance_bucket_id=existing.leave_balance_bucket_id,
        leave_transaction_id=posted.leave_transaction_id,
        quantity=quantity,
    )


def _write_off(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    quantity: Decimal,
    reason: str,
    key: str,
    bucket_id: uuid.UUID | None,
) -> AdjustmentResult:
    if type(bucket_id) is not uuid.UUID:
        raise AdjustmentError("a negative adjustment requires leave_balance_bucket_id")
    balance = _lock_snapshot(
        session, job_code, type_code, leave_year, create=False
    )
    if balance is None:
        raise AdjustmentNotFound("leave balance does not exist")
    buckets = _lock_buckets(session, balance)
    bucket = next(
        (row for row in buckets if row.leave_balance_bucket_id == bucket_id),
        None,
    )
    if bucket is None:
        raise AdjustmentNotFound("leave balance bucket does not exist")
    validate_balance(session, balance)
    before = _movement(session, key)
    if before is None:
        _require_available(session, balance, bucket, quantity)
    posted = post_transaction(
        session,
        LedgerPost(
            entry_type="hr_adjustment",
            idempotency_key=key,
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="hr",
            actor_user_id=actor_user_id,
            written_off_delta=quantity,
            reason=reason,
        ),
    )
    session.flush()
    validate_balance(session, balance)
    return AdjustmentResult(
        status="replayed" if before is not None else "posted",
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        leave_transaction_id=posted.leave_transaction_id,
        quantity=-quantity,
    )


def _require_available(
    session: Session,
    balance: nc_leave_balance,
    bucket: nc_leave_balance_bucket,
    quantity: Decimal,
) -> None:
    grouped = _transactions_by_bucket(_transactions(session, balance.leave_balance_id))
    available = _effective_available(
        bucket, grouped.get(bucket.leave_balance_bucket_id, ())
    )
    if quantity <= available:
        return
    if _quantity_column(bucket.reserved_quantity) > _ZERO:
        raise AdjustmentError("adjustment would consume reserved quantity")
    raise AdjustmentError("adjustment would reduce available quantity below zero")


def _require_same_credit(
    bucket: nc_leave_balance_bucket,
    balance: nc_leave_balance,
    quantity: Decimal,
    credit_date: date,
) -> None:
    if bucket.leave_balance_id != balance.leave_balance_id:
        raise AdjustmentConflict("adjustment key is already used by another balance")
    if (
        _quantity_column(bucket.original_quantity) != quantity
        or bucket.credit_date != credit_date
        or bucket.source != "hr_adjustment"
    ):
        raise AdjustmentConflict("adjustment key is already used by a different credit")


def _insert_bucket(
    session: Session,
    *,
    balance: nc_leave_balance,
    credit_date: date,
    quantity: Decimal,
    key: str,
) -> nc_leave_balance_bucket:
    row = nc_leave_balance_bucket(
        leave_balance_id=balance.leave_balance_id,
        job_code=balance.job_code,
        leave_type_id=balance.leave_type_id,
        type_code=balance.type_code,
        leave_year=balance.leave_year,
        source="hr_adjustment",
        credit_date=credit_date,
        original_quantity=quantity,
        reserved_quantity=_ZERO,
        used_quantity=_ZERO,
        expired_quantity=_ZERO,
        transferred_quantity=_ZERO,
        written_off_quantity=_ZERO,
        idempotency_key=key,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        if row in session:
            session.expunge(row)
        found = _bucket_by_key(session, key)
        if found is None:
            raise AdjustmentConflict("adjustment bucket was not stored") from exc
        _require_same_credit(found, balance, quantity, credit_date)
        return found
    return row


def _lock_snapshot(
    session: Session,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    *,
    create: bool,
) -> nc_leave_balance | None:
    statement = (
        select(nc_leave_balance)
        .where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == leave_year,
        )
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    found = session.scalars(statement).one_or_none()
    if found is not None or not create:
        return found
    leave_type = _leave_type(session, leave_year, type_code)
    row = nc_leave_balance(
        job_code=job_code,
        leave_type_id=leave_type.leave_type_id,
        type_code=type_code,
        leave_year=leave_year,
        credited_quantity=_ZERO,
        reserved_quantity=_ZERO,
        used_quantity=_ZERO,
        expired_quantity=_ZERO,
        transferred_quantity=_ZERO,
        written_off_quantity=_ZERO,
        carried_in_quantity=_ZERO,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        if row in session:
            session.expunge(row)
        found = session.scalars(statement).one_or_none()
        if found is None:
            raise
        return found
    if _postgresql(session):
        session.refresh(row, with_for_update=True)
    return row


def _lock_buckets(
    session: Session, balance: nc_leave_balance
) -> list[nc_leave_balance_bucket]:
    statement = (
        select(nc_leave_balance_bucket)
        .where(nc_leave_balance_bucket.leave_balance_id == balance.leave_balance_id)
        .order_by(
            nc_leave_balance_bucket.credit_date,
            nc_leave_balance_bucket.leave_balance_bucket_id,
        )
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    return list(session.scalars(statement).all())


def _leave_type(session: Session, leave_year: int, type_code: str) -> nc_leave_type:
    policies = list(
        session.scalars(
            select(nc_leave_policy).where(
                nc_leave_policy.effective_from == date(leave_year, 1, 1)
            )
        ).all()
    )
    if len(policies) != 1:
        raise AdjustmentError("leave policy for 1 January of the leave year does not exist")
    leave_type = session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policies[0].leave_policy_id,
            nc_leave_type.type_code == type_code,
        )
    ).one_or_none()
    if leave_type is None:
        raise AdjustmentError("leave type does not exist")
    return leave_type


def _employee(session: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    employee = session.get(nc_EmployeeDetails, job_code)
    if employee is None:
        raise AdjustmentNotFound("employee does not exist")
    if employee.deleted is not False:
        raise AdjustmentError("employee is not active")
    return employee


def _bucket_by_key(session: Session, key: str) -> nc_leave_balance_bucket | None:
    return session.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.idempotency_key == key
        )
    ).one_or_none()


def _movement(session: Session, key: str) -> nc_leave_transaction | None:
    return session.scalars(
        select(nc_leave_transaction).where(nc_leave_transaction.idempotency_key == key)
    ).one_or_none()


def _lock_active_reviewer(session: Session, user_id: uuid.UUID) -> uuid.UUID:
    """Lock the actor's membership row and accept only an active reviewer."""

    user_id = _uuid(user_id, "actor_user_id")
    statement = (
        select(nc_leave_hr_reviewer)
        .where(nc_leave_hr_reviewer.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    row = session.scalars(statement).one_or_none()
    if row is None or row.is_active is not True:
        raise AdjustmentForbidden("an active HR reviewer is required")
    return user_id


def _key(token: object) -> str:
    if type(token) is not str or token.strip() == "" or token != token.strip():
        raise AdjustmentError("token must be a non-blank string")
    key = f"{_KEY_PREFIX}{token}"
    if len(key) > 150:
        raise AdjustmentError("token is too long")
    return key


def _reason(value: object) -> str:
    if type(value) is not str or value.strip() == "" or len(value.strip()) > 500:
        raise AdjustmentError("reason must be a non-blank string of at most 500 characters")
    return value.strip()


def _quantity(value: object) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value == _ZERO:
        raise AdjustmentError("quantity must be a non-zero Decimal")
    if value != value.quantize(_FOUR_PLACES):
        raise AdjustmentError("quantity must have four decimal places")
    return value.quantize(_FOUR_PLACES)


def _quantity_column(value: object) -> Decimal:
    if type(value) is not Decimal:
        raise AdjustmentError("stored quantity must be a Decimal")
    return value


def _credit_date(value: object, leave_year: int) -> date:
    if type(value) is not date:
        raise AdjustmentError("credit_date must be a date")
    if value < date(leave_year, 1, 1) or value > date(leave_year, 12, 31):
        raise AdjustmentError("credit_date must fall in the leave year")
    return value


def _type_code(value: object) -> str:
    if type(value) is not str or value not in _TYPES:
        raise AdjustmentError("leave type is not valid")
    return value


def _year(value: object) -> int:
    if type(value) is not int or value < MIN_LEAVE_YEAR or value > MAX_LEAVE_YEAR:
        raise AdjustmentError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    return value


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise AdjustmentError(f"{name} must be a UUID")
    return value


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"
