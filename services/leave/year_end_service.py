"""Year-end expiry and earned-leave carry-forward.

Effective available quantity is expired or carried. That is the opening
credit net of reversals, minus reserved, used, expired, transferred, and
written-off quantity, and it is never above the generated column. A reversed
credit keeps its original quantity, so the generated column alone is not the
amount to close. Reserved quantity stays on the source bucket. EL carry uses
the cap on the policy whose ``effective_from`` is 1 January of the year
being closed, and the newest effective credits are expired first. Each
carried portion becomes its own bucket dated 1 January of the next year.
The next year stays within ``MAX_LEAVE_YEAR``.

A type that carries forward and does not expire at year end
(``expires_at_leave_year_end`` false; EL under the HR policy effective 1 September 2026)
carries its whole effective available quantity: nothing is expired and no cap applies. The
60-day maximum is not a year-end rule: days above 60 stay in the balance as pending
encashment (see ``services.leave.el_position``). Such carry buckets record the carried
total as ``applied_cap_quantity``.

Ledger keys are ``expire-cap:{source_bucket_id}:{from_year}``,
``carry-out:{source_bucket_id}:{to_year}``, and
``carry-in:{source_bucket_id}:{to_year}``. A second run finds those keys and
does not post them again.

The caller owns the transaction. This module does not commit or roll it
back, and it does not insert ``nc_notification``.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_transaction
from models.leave_policy import nc_leave_policy, nc_leave_type
from services.leave.balance_service import (
    BalanceConsistencyError,
    _effective_available,
    _transactions,
    _transactions_by_bucket,
    validate_balance,
)
from services.leave.ledger import LedgerPost, post_transaction
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR

_ZERO = Decimal("0.0000")
_TYPES = frozenset({"EL"})


class YearEndError(ValueError):
    """The year-end close was refused."""

    status_code = 422


class YearEndNotFound(YearEndError):
    """The employee does not exist."""

    status_code = 404


@dataclass(frozen=True, slots=True)
class YearEndOutcome:
    """One employee and leave type after a year-end attempt.

    ``processed`` means this call finished the open buckets. ``replayed``
    means they were already closed. ``absent`` means there is no snapshot
    to close, and none is created.
    """

    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    expired_quantity: Decimal
    carried_quantity: Decimal


@dataclass(frozen=True, slots=True)
class _Portion:
    bucket: nc_leave_balance_bucket
    expire: Decimal
    carry: Decimal


def process_year_end(
    session: Session,
    *,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
) -> YearEndOutcome:
    """Expire or carry one employee's balance for ``leave_year``.

    The snapshot is locked first, then its buckets from the oldest credit
    date to the newest. A missing snapshot stays missing.
    """

    job_code = _uuid(job_code, "job_code")
    type_code = _type_code(type_code)
    leave_year = _year(leave_year)
    _employee(session, job_code)
    try:
        with session.begin_nested():
            return _close(
                session,
                job_code=job_code,
                type_code=type_code,
                leave_year=leave_year,
            )
    except BalanceConsistencyError as exc:
        raise YearEndError(str(exc)) from exc


def _close(
    session: Session,
    *,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
) -> YearEndOutcome:
    balance = _lock_snapshot(session, job_code, type_code, leave_year)
    if balance is None:
        return YearEndOutcome(
            job_code=job_code,
            type_code=type_code,
            leave_year=leave_year,
            status="absent",
            expired_quantity=_ZERO,
            carried_quantity=_ZERO,
        )
    buckets = _lock_buckets(session, balance)
    if buckets and all(bucket.expiry_processed_at is not None for bucket in buckets):
        return YearEndOutcome(
            job_code=job_code,
            type_code=type_code,
            leave_year=leave_year,
            status="replayed",
            expired_quantity=_ZERO,
            carried_quantity=_ZERO,
        )
    leave_type = _leave_type(session, leave_year, type_code)
    validate_balance(session, balance)
    carry_all = _carries_everything(leave_type)
    portions = _portions(
        session,
        buckets,
        _cap(leave_type),
        leave_year,
        _effective_quantities(session, buckets),
        carry_all=carry_all,
    )
    carried = sum((portion.carry for portion in portions), _ZERO)
    destination = None
    if carried > _ZERO:
        destination = _lock_snapshot(
            session, job_code, type_code, leave_year + 1, create_from=balance
        )
    expired = _ZERO
    posted_carry = _ZERO
    for portion in portions:
        _post_source(session, portion, leave_year)
        expired += portion.expire
        posted_carry += portion.carry
    if destination is not None:
        applied = carried if carry_all else _cap(leave_type)
        _post_carries(session, portions, destination, applied, leave_year + 1)
    for portion in portions:
        _stamp(portion.bucket, leave_year)
    session.flush()
    validate_balance(session, balance)
    if destination is not None:
        validate_balance(session, destination)
    return YearEndOutcome(
        job_code=job_code,
        type_code=type_code,
        leave_year=leave_year,
        status="processed",
        expired_quantity=expired,
        carried_quantity=posted_carry,
    )


def _portions(
    session: Session,
    buckets: list[nc_leave_balance_bucket],
    cap: Decimal | None,
    leave_year: int,
    effective: dict[uuid.UUID, Decimal],
    *,
    carry_all: bool = False,
) -> list[_Portion]:
    """Split each open bucket into the amount to expire and the amount to carry.

    Buckets that already have an expiry or carry-out row keep that posted
    amount. Only untouched effective quantity joins the newest-first walk.
    """

    to_year = leave_year + 1
    fresh: list[nc_leave_balance_bucket] = []
    resumed: list[_Portion] = []
    for bucket in buckets:
        if bucket.expiry_processed_at is not None:
            continue
        available = effective[bucket.leave_balance_bucket_id]
        expiry = _movement(session, _expire_key(bucket, leave_year))
        carry_out = _movement(session, _carry_out_key(bucket, to_year))
        if expiry is None and carry_out is None:
            fresh.append(bucket)
            continue
        if carry_out is not None and available != _ZERO:
            raise YearEndError("carried bucket still has available quantity")
        expire = _ZERO if expiry is not None else available
        carry = (
            _quantity(carry_out.transferred_delta)
            if carry_out is not None
            else available
        )
        if expiry is not None and carry_out is None:
            expire = _ZERO
            carry = available
        resumed.append(_Portion(bucket, expire, carry))
    eligible = sum(
        (effective[bucket.leave_balance_bucket_id] for bucket in fresh),
        _ZERO,
    )
    if carry_all:
        excess = _ZERO
    else:
        excess = eligible if cap is None else max(_ZERO, eligible - cap)
    remaining = excess
    planned: list[_Portion] = []
    for bucket in sorted(
        fresh,
        key=lambda item: (item.credit_date, item.leave_balance_bucket_id),
        reverse=True,
    ):
        available = effective[bucket.leave_balance_bucket_id]
        expire = available if available < remaining else remaining
        planned.append(_Portion(bucket, expire, available - expire))
        remaining -= expire
    if remaining != _ZERO:
        raise YearEndError("expiry walk did not consume the excess")
    return planned + resumed


def _post_source(session: Session, portion: _Portion, leave_year: int) -> None:
    bucket = portion.bucket
    if portion.expire > _ZERO and _movement(session, _expire_key(bucket, leave_year)) is None:
        post_transaction(
            session,
            LedgerPost(
                entry_type="expiry",
                idempotency_key=_expire_key(bucket, leave_year),
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                expired_delta=portion.expire,
            ),
        )
    to_year = leave_year + 1
    if portion.carry > _ZERO and _movement(session, _carry_out_key(bucket, to_year)) is None:
        post_transaction(
            session,
            LedgerPost(
                entry_type="carry_forward_out",
                idempotency_key=_carry_out_key(bucket, to_year),
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                transferred_delta=portion.carry,
            ),
        )


def _post_carries(
    session: Session,
    portions: list[_Portion],
    destination: nc_leave_balance,
    cap: Decimal | None,
    to_year: int,
) -> None:
    if cap is None:
        raise YearEndError("carry forward cap is missing")
    ordered = sorted(
        (portion for portion in portions if portion.carry > _ZERO),
        key=lambda portion: (
            portion.bucket.credit_date,
            portion.bucket.leave_balance_bucket_id,
        ),
    )
    for portion in ordered:
        bucket = _carry_bucket(session, portion, destination, cap, to_year)
        key = _carry_in_key(portion.bucket, to_year)
        if _movement(session, key) is None:
            post_transaction(
                session,
                LedgerPost(
                    entry_type="carry_forward_in",
                    idempotency_key=key,
                    leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                    actor_kind="system",
                    credited_delta=portion.carry,
                ),
            )


def _carry_bucket(
    session: Session,
    portion: _Portion,
    destination: nc_leave_balance,
    cap: Decimal,
    to_year: int,
) -> nc_leave_balance_bucket:
    source = portion.bucket
    key = _carry_in_key(source, to_year)
    found = _bucket_by_key(session, key)
    if found is not None:
        if _quantity(found.original_quantity) != portion.carry:
            raise YearEndError("carry key is already used by a different quantity")
        return found
    row = nc_leave_balance_bucket(
        leave_balance_id=destination.leave_balance_id,
        job_code=destination.job_code,
        leave_type_id=destination.leave_type_id,
        type_code=destination.type_code,
        leave_year=to_year,
        source="carry_forward",
        credit_date=date(to_year, 1, 1),
        original_quantity=portion.carry,
        reserved_quantity=_ZERO,
        used_quantity=_ZERO,
        expired_quantity=_ZERO,
        transferred_quantity=_ZERO,
        written_off_quantity=_ZERO,
        source_bucket_id=source.leave_balance_bucket_id,
        source_credit_date=source.credit_date,
        applied_cap_quantity=cap,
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
            raise YearEndError("carry bucket was not stored") from exc
        if _quantity(found.original_quantity) != portion.carry:
            raise YearEndError("carry key is already used by a different quantity") from exc
        return found
    return row


def _effective_quantities(
    session: Session, buckets: list[nc_leave_balance_bucket]
) -> dict[uuid.UUID, Decimal]:
    """Effective available quantity for each bucket, using the balance service.

    The generated column is original minus consumed components. It does not
    shrink when the opening credit is reversed.
    """

    if not buckets:
        return {}
    grouped = _transactions_by_bucket(
        _transactions(session, buckets[0].leave_balance_id)
    )
    return {
        bucket.leave_balance_bucket_id: _effective_available(
            bucket, grouped.get(bucket.leave_balance_bucket_id, ())
        )
        for bucket in buckets
    }


def _stamp(bucket: nc_leave_balance_bucket, leave_year: int) -> None:
    if bucket.expiry_date is None:
        bucket.expiry_date = date(leave_year, 12, 31)
    bucket.expiry_processed_at = datetime.now(timezone.utc)


def _lock_snapshot(
    session: Session,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    *,
    create_from: nc_leave_balance | None = None,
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
    if found is not None or create_from is None:
        return found
    row = nc_leave_balance(
        job_code=create_from.job_code,
        leave_type_id=create_from.leave_type_id,
        type_code=create_from.type_code,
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
        raise YearEndError("leave policy for 1 January of the leave year does not exist")
    leave_type = session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policies[0].leave_policy_id,
            nc_leave_type.type_code == type_code,
        )
    ).one_or_none()
    if leave_type is None:
        raise YearEndError("leave type does not exist")
    return leave_type


def _carries_everything(leave_type: nc_leave_type) -> bool:
    """Carry forward without expiry or cap (``expires_at_leave_year_end`` false)."""
    return leave_type.allow_carry_forward is True and leave_type.expires_at_leave_year_end is False


def _cap(leave_type: nc_leave_type) -> Decimal | None:
    if leave_type.allow_carry_forward is not True:
        return None
    cap = leave_type.carry_forward_cap
    if type(cap) is not Decimal or not cap.is_finite() or cap < _ZERO:
        raise YearEndError("carry forward cap is missing")
    return cap


def _movement(session: Session, key: str) -> nc_leave_transaction | None:
    return session.scalars(
        select(nc_leave_transaction).where(nc_leave_transaction.idempotency_key == key)
    ).one_or_none()


def _bucket_by_key(session: Session, key: str) -> nc_leave_balance_bucket | None:
    return session.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.idempotency_key == key
        )
    ).one_or_none()


def _employee(session: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    employee = session.get(nc_EmployeeDetails, job_code)
    if employee is None:
        raise YearEndNotFound("employee does not exist")
    if employee.deleted is not False:
        raise YearEndError("employee is not active")
    return employee


def _expire_key(bucket: nc_leave_balance_bucket, leave_year: int) -> str:
    return f"expire-cap:{bucket.leave_balance_bucket_id}:{leave_year}"


def carry_released_quantity(
    session: Session,
    bucket: nc_leave_balance_bucket,
    quantity: Decimal,
    trigger_transaction_id: uuid.UUID,
) -> None:
    """Carry days released after year-end into the next open leave year (no forfeiture).

    Called right after a release or restoration on a bucket whose year is already closed and
    whose type carries everything forward (``ledger.closed_bucket_carries_forward``): the
    release posted no expiry, so the days are available on the closed bucket and are moved,
    exactly like a year-end carry, into a new ``carry_forward`` bucket dated 1 January of the
    next year. If that year is closed too, the days continue to the first open year.

    Keys derive from the triggering release (``late-carry-out:``, ``late-carry:`` and
    ``late-carry-in:`` + transaction id + year), so a replayed release replays the carry and
    never collides with the year-end's own one-carry-per-bucket keys. The caller owns the
    transaction.
    """
    if quantity <= _ZERO:
        return
    source = bucket
    year = bucket.leave_year
    while True:
        to_year = _year(year + 1)
        source_balance = session.get(nc_leave_balance, source.leave_balance_id)
        out_key = f"late-carry-out:{trigger_transaction_id}:{to_year}"
        if _movement(session, out_key) is None:
            post_transaction(
                session,
                LedgerPost(
                    entry_type="carry_forward_out",
                    idempotency_key=out_key,
                    leave_balance_bucket_id=source.leave_balance_bucket_id,
                    actor_kind="system",
                    transferred_delta=quantity,
                ),
            )
        destination = _lock_snapshot(
            session, source.job_code, source.type_code, to_year, create_from=source_balance
        )
        carried = _late_carry_bucket(session, source, destination, quantity, to_year, trigger_transaction_id)
        in_key = f"late-carry-in:{trigger_transaction_id}:{to_year}"
        if _movement(session, in_key) is None:
            post_transaction(
                session,
                LedgerPost(
                    entry_type="carry_forward_in",
                    idempotency_key=in_key,
                    leave_balance_bucket_id=carried.leave_balance_bucket_id,
                    actor_kind="system",
                    credited_delta=quantity,
                ),
            )
        session.flush()
        validate_balance(session, source_balance)
        validate_balance(session, destination)
        if not _year_closed(session, destination, exclude=carried):
            return
        _stamp(carried, to_year)          # that year is closed as well: keep going
        source, year = carried, to_year


def _year_closed(
    session: Session, balance: nc_leave_balance, *, exclude: nc_leave_balance_bucket
) -> bool:
    return session.scalars(
        select(nc_leave_balance_bucket.leave_balance_bucket_id).where(
            nc_leave_balance_bucket.leave_balance_id == balance.leave_balance_id,
            nc_leave_balance_bucket.leave_balance_bucket_id != exclude.leave_balance_bucket_id,
            nc_leave_balance_bucket.expiry_processed_at.is_not(None),
        ).limit(1)
    ).first() is not None


def _late_carry_bucket(
    session: Session,
    source: nc_leave_balance_bucket,
    destination: nc_leave_balance,
    quantity: Decimal,
    to_year: int,
    trigger_transaction_id: uuid.UUID,
) -> nc_leave_balance_bucket:
    key = f"late-carry:{trigger_transaction_id}:{to_year}"
    found = _bucket_by_key(session, key)
    if found is not None:
        if _quantity(found.original_quantity) != quantity:
            raise YearEndError("late carry key is already used by a different quantity")
        return found
    row = nc_leave_balance_bucket(
        leave_balance_id=destination.leave_balance_id,
        job_code=destination.job_code,
        leave_type_id=destination.leave_type_id,
        type_code=destination.type_code,
        leave_year=to_year,
        source="carry_forward",
        credit_date=date(to_year, 1, 1),
        original_quantity=quantity,
        reserved_quantity=_ZERO,
        used_quantity=_ZERO,
        expired_quantity=_ZERO,
        transferred_quantity=_ZERO,
        written_off_quantity=_ZERO,
        source_bucket_id=source.leave_balance_bucket_id,
        source_credit_date=source.credit_date,
        applied_cap_quantity=quantity,      # no cap: the whole released quantity
        idempotency_key=key,
    )
    with session.begin_nested():
        session.add(row)
        session.flush()
    return row


def _carry_out_key(bucket: nc_leave_balance_bucket, to_year: int) -> str:
    return f"carry-out:{bucket.leave_balance_bucket_id}:{to_year}"


def _carry_in_key(bucket: nc_leave_balance_bucket, to_year: int) -> str:
    return f"carry-in:{bucket.leave_balance_bucket_id}:{to_year}"


def _type_code(value: object) -> str:
    if type(value) is not str or value not in _TYPES:
        raise YearEndError("leave type must be EL")
    return value


def _year(value: object) -> int:
    if type(value) is not int or value < MIN_LEAVE_YEAR or value >= MAX_LEAVE_YEAR:
        raise YearEndError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR - 1}"
        )
    return value


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise YearEndError(f"{name} must be a UUID")
    return value


def _quantity(value: object) -> Decimal:
    if type(value) is not Decimal or not value.is_finite():
        raise YearEndError("quantity must be a finite Decimal")
    return value


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"
