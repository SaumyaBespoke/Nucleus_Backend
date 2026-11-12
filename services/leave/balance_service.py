"""Leave balance reads and FIFO reservation.

The implementation plan names this module ``balance_service``. It locks the
snapshot, then buckets in FIFO order, splits one ``0.5000`` session across
those buckets, and writes the allocation rows. Quantity movement is a
``reservation`` post through the ledger. This module does not approve,
notify, accrue, or create the request.

Reads do not insert a missing snapshot and do not lock. The stored
``available_quantity`` column is original minus consumed components.
Reserved quantity is not treated as used.

A reservation is funded by effective credit: the opening credit, net of
reversals of that row, minus reserved, used, expired, transferred, and
written-off quantity. That amount is never above the generated column.
A reversed credit keeps its original quantity and is not selected.

A credit's ``credit_date`` is the FIFO key. Carry-forward uses 1 January of
the leave year it enters, so it sorts ahead of that year's month-end
credits. ``source_credit_date`` is an audit value and is not part of the
order. A bucket dated after the session being reserved is a future credit
and is not consumed.

The caller owns the transaction. Reservation writes use a savepoint. This
module does not commit or roll back the caller.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_policy import nc_leave_type
from models.leave_request import nc_leave_request, nc_leave_request_day
from services.leave.ledger import ZERO, LedgerPost, post_transaction
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR, SESSION_QUANTITY

_TYPE_CODES = frozenset({"CL", "SL", "EL"})
_ACCRUAL_SOURCES = frozenset({"upfront", "monthly_accrual"})
_COMPONENTS = (
    "reserved_quantity",
    "used_quantity",
    "expired_quantity",
    "transferred_quantity",
    "written_off_quantity",
)
_LEDGER_COMPONENTS = (
    ("reserved_quantity", "reserved_delta"),
    ("used_quantity", "used_delta"),
    ("expired_quantity", "expired_delta"),
    ("transferred_quantity", "transferred_delta"),
    ("written_off_quantity", "written_off_delta"),
)
_DELTA_FIELDS = (
    "credited_delta",
    "reserved_delta",
    "used_delta",
    "expired_delta",
    "transferred_delta",
    "written_off_delta",
)
_CREDIT_ENTRY = {
    "upfront": "upfront_credit",
    "monthly_accrual": "monthly_accrual",
    "carry_forward": "carry_forward_in",
    "hr_adjustment": "hr_adjustment",
}


class BalanceError(ValueError):
    """The balance operation was refused."""


class BalanceNotFound(BalanceError):
    """No snapshot exists for the employee, leave type, and year."""


class BalanceReferenceError(BalanceError):
    """An employee, leave type, or request reference is not valid."""


class BalanceConsistencyError(BalanceError):
    """Snapshot and bucket quantities do not agree. Nothing was changed."""


class InsufficientBalance(BalanceError):
    """The eligible buckets cannot fill the session."""


@dataclass(frozen=True)
class BucketView:
    """One credit bucket, in FIFO position relative to its siblings."""

    leave_balance_bucket_id: uuid.UUID
    source: str
    credit_date: date
    source_credit_date: date | None
    original_quantity: Decimal
    reserved_quantity: Decimal
    used_quantity: Decimal
    expired_quantity: Decimal
    transferred_quantity: Decimal
    written_off_quantity: Decimal
    available_quantity: Decimal


@dataclass(frozen=True)
class BalanceView:
    """One snapshot and its buckets.

    ``entitled_quantity`` is the leave type's annual entitlement, not a
    snapshot column. ``accrued_quantity`` is the effective upfront and
    monthly credit, after reversals. Carry-forward remains
    ``carried_in_quantity``. ``original_quantity`` on each bucket is the
    historical posting and is not reduced by a reversal.
    """

    leave_balance_id: uuid.UUID
    job_code: uuid.UUID
    leave_type_id: uuid.UUID
    type_code: str
    display_name: str
    leave_year: int
    entitled_quantity: Decimal
    accrued_quantity: Decimal
    credited_quantity: Decimal
    carried_in_quantity: Decimal
    reserved_quantity: Decimal
    used_quantity: Decimal
    expired_quantity: Decimal
    transferred_quantity: Decimal
    written_off_quantity: Decimal
    available_quantity: Decimal
    buckets: tuple[BucketView, ...]


def get_balance(
    session: Session,
    *,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
) -> BalanceView:
    """Return one snapshot. A missing snapshot is an error, not a zero balance."""

    _require_employee(session, job_code)
    _require_year(leave_year)
    _require_type_code(type_code)
    balance = _find_snapshot(session, job_code, type_code, leave_year, lock=False)
    if balance is None:
        raise BalanceNotFound("leave balance does not exist")
    return _view(session, balance)


def list_balances(
    session: Session,
    *,
    job_code: uuid.UUID,
    leave_year: int,
) -> tuple[BalanceView, ...]:
    """Return every snapshot for the employee and year.

    An employee with no snapshots gets an empty tuple. An unknown employee
    is an error.
    """

    _require_employee(session, job_code)
    _require_year(leave_year)
    balances = session.scalars(
        select(nc_leave_balance)
        .join(
            nc_leave_type,
            nc_leave_type.leave_type_id == nc_leave_balance.leave_type_id,
        )
        .where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.leave_year == leave_year,
        )
        .order_by(nc_leave_type.sort_order, nc_leave_balance.type_code)
    ).all()
    return tuple(_view(session, balance) for balance in balances)


def eligible_buckets(
    session: Session,
    *,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    on: date,
    lock: bool = False,
) -> tuple[nc_leave_balance_bucket, ...]:
    """Return buckets that can fund a session on ``on``.

    Order is ``credit_date`` ascending, then the bucket primary key
    ascending. Exhausted buckets, buckets credited after ``on``, and
    buckets with no effective credit left are omitted. ``lock`` follows
    the ledger order: snapshot, then these buckets.
    """

    _require_employee(session, job_code)
    _require_year(leave_year)
    _require_type_code(type_code)
    if type(on) is not date:
        raise BalanceError("session date is not valid")
    balance = _find_snapshot(session, job_code, type_code, leave_year, lock=lock)
    if balance is None:
        raise BalanceNotFound("leave balance does not exist")
    validate_balance(session, balance)
    return tuple(
        bucket
        for bucket, _amount in _fundable_buckets(
            session,
            balance.leave_balance_id,
            through=on,
            lock=lock,
        )
    )


def validate_balance(session: Session, balance: nc_leave_balance) -> None:
    """Raise when the snapshot, buckets, and ledger movements disagree.

    Each bucket has one opening credit row. Its entry type matches the
    bucket source, and its ``credited_delta`` equals ``original_quantity``.
    Effective credit is that amount plus reversals of that same row. A
    missing opening credit is inconsistent; ``original_quantity`` does not
    stand in for it. Carry-forward effective carried-in is that same net.

    A reversal names an original movement, copies the opposite of every
    delta, and is the only reversal of that movement.

    Bucket ``available_quantity`` remains original minus the consumed
    components. Snapshot ``available_quantity`` uses the effective credited
    quantity. Neither value is rewritten by this check.
    """

    session.refresh(balance)
    buckets = _all_buckets(session, balance.leave_balance_id)
    for bucket in buckets:
        session.refresh(bucket)
    _require_same_owner(balance, buckets)
    transactions = _transactions(session, balance.leave_balance_id)
    by_id = {row.leave_transaction_id: row for row in transactions}
    _require_reversal_pairs(transactions, by_id)
    grouped = _transactions_by_bucket(transactions)
    credited = _quantity(balance.credited_quantity, "credited quantity")
    carried_in = _quantity(balance.carried_in_quantity, "carried-in quantity")
    if carried_in < ZERO or carried_in > credited:
        raise BalanceConsistencyError(
            "carried-in quantity must stay within credited quantity"
        )
    effective_credited = ZERO
    effective_carried = ZERO
    component_totals = {name: ZERO for name in _COMPONENTS}
    for bucket in buckets:
        bucket_rows = grouped.get(bucket.leave_balance_bucket_id, ())
        original = _quantity(bucket.original_quantity, "original quantity")
        effective = _effective_credit(bucket, bucket_rows)
        effective_credited += effective
        if bucket.source == "carry_forward":
            effective_carried += effective
        consumed = ZERO
        for name in _COMPONENTS:
            amount = _quantity(getattr(bucket, name), name)
            component_totals[name] += amount
            consumed += amount
        available = _quantity(bucket.available_quantity, "available quantity")
        if available != original - consumed or available < ZERO:
            raise BalanceConsistencyError(
                "bucket available quantity does not match its components"
            )
    if credited != effective_credited:
        raise BalanceConsistencyError(
            "credited quantity does not match the ledger movements"
        )
    if carried_in != effective_carried:
        raise BalanceConsistencyError(
            "carried-in quantity does not match the ledger movements"
        )
    consumed = ZERO
    for name in _COMPONENTS:
        amount = _quantity(getattr(balance, name), name)
        if amount != component_totals[name]:
            raise BalanceConsistencyError(
                "snapshot quantities do not match the sum of its buckets"
            )
        consumed += amount
    available = _quantity(balance.available_quantity, "available quantity")
    if available != credited - consumed or available < ZERO:
        raise BalanceConsistencyError(
            "snapshot available quantity does not match its components"
        )
    _require_ledger_components(balance, transactions)


def reserve_request(
    session: Session,
    *,
    leave_request_code: uuid.UUID,
    actor_kind: str,
    actor_user_id: uuid.UUID | None = None,
) -> tuple[nc_leave_allocation, ...]:
    """Reserve each session of an existing request from FIFO buckets.

    Sessions are filled in date order, then ``first_half`` before
    ``second_half``. A session of ``0.5000`` continues into the next bucket
    that still has effective credit. If any session cannot be filled, no
    allocation from this call remains. A second call for the same cycle
    returns the existing rows and does not post again.
    """

    if type(leave_request_code) is not uuid.UUID:
        raise BalanceReferenceError("leave request does not exist")
    request = session.get(nc_leave_request, leave_request_code)
    if request is None:
        raise BalanceReferenceError("leave request does not exist")
    if request.status != "pending":
        raise BalanceError("leave request is not pending")
    if request.reservation_cycle != 1:
        raise BalanceError("reservation cycle is not valid")
    days = _request_days(session, request)
    if not days:
        raise BalanceError("leave request has no sessions")
    expected = SESSION_QUANTITY * len(days)
    if _quantity(request.total_quantity, "request quantity") != expected:
        raise BalanceConsistencyError(
            "request quantity does not match its sessions"
        )
    balance = _find_snapshot(
        session,
        request.job_code,
        request.type_code,
        request.leave_year,
        lock=True,
    )
    if balance is None:
        raise BalanceNotFound("leave balance does not exist")
    if (
        balance.leave_type_id != request.leave_type_id
        or balance.job_code != request.job_code
    ):
        raise BalanceReferenceError("leave request does not match the balance")
    validate_balance(session, balance)
    existing = _existing_allocations(session, days, request.reservation_cycle)
    if existing is not None:
        _require_posted_reservations(session, existing, request.reservation_cycle)
        return existing
    fundable = _fundable_buckets(
        session,
        balance.leave_balance_id,
        through=max(day.leave_date for day in days),
        lock=True,
    )
    planned: dict[uuid.UUID, Decimal] = defaultdict(lambda: ZERO)
    plan = [
        (day, _plan_slices(fundable, day.leave_date, planned))
        for day in days
    ]
    allocations: list[nc_leave_allocation] = []
    with session.begin_nested():
        for day, slices in plan:
            for bucket, quantity in slices:
                allocation = nc_leave_allocation(
                    leave_request_day_id=day.leave_request_day_id,
                    leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                    reservation_cycle=request.reservation_cycle,
                    quantity=quantity,
                )
                session.add(allocation)
                session.flush()
                post_transaction(
                    session,
                    LedgerPost(
                        entry_type="reservation",
                        idempotency_key=_reservation_key(
                            day.leave_request_day_id,
                            request.reservation_cycle,
                            bucket.leave_balance_bucket_id,
                        ),
                        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                        actor_kind=actor_kind,
                        actor_user_id=actor_user_id,
                        reserved_delta=quantity,
                        leave_allocation_id=allocation.leave_allocation_id,
                        leave_request_code=request.leave_request_code,
                        leave_request_day_id=day.leave_request_day_id,
                    ),
                )
                allocations.append(allocation)
    return tuple(allocations)


def _view(session: Session, balance: nc_leave_balance) -> BalanceView:
    validate_balance(session, balance)
    leave_type = session.get(nc_leave_type, balance.leave_type_id)
    if leave_type is None or leave_type.type_code != balance.type_code:
        raise BalanceReferenceError("leave type does not match the balance")
    buckets = _all_buckets(session, balance.leave_balance_id)
    grouped = _transactions_by_bucket(
        _transactions(session, balance.leave_balance_id)
    )
    accrued = ZERO
    views: list[BucketView] = []
    for bucket in buckets:
        original = _quantity(bucket.original_quantity, "original quantity")
        if bucket.source in _ACCRUAL_SOURCES:
            accrued += _effective_credit(
                bucket, grouped.get(bucket.leave_balance_bucket_id, ())
            )
        views.append(
            BucketView(
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                source=bucket.source,
                credit_date=bucket.credit_date,
                source_credit_date=bucket.source_credit_date,
                original_quantity=original,
                reserved_quantity=_quantity(
                    bucket.reserved_quantity, "reserved quantity"
                ),
                used_quantity=_quantity(bucket.used_quantity, "used quantity"),
                expired_quantity=_quantity(
                    bucket.expired_quantity, "expired quantity"
                ),
                transferred_quantity=_quantity(
                    bucket.transferred_quantity, "transferred quantity"
                ),
                written_off_quantity=_quantity(
                    bucket.written_off_quantity, "written-off quantity"
                ),
                available_quantity=_quantity(
                    bucket.available_quantity, "available quantity"
                ),
            )
        )
    return BalanceView(
        leave_balance_id=balance.leave_balance_id,
        job_code=balance.job_code,
        leave_type_id=balance.leave_type_id,
        type_code=balance.type_code,
        display_name=leave_type.display_name,
        leave_year=balance.leave_year,
        entitled_quantity=_quantity(
            leave_type.annual_entitlement, "entitled quantity"
        ),
        accrued_quantity=accrued,
        credited_quantity=_quantity(balance.credited_quantity, "credited quantity"),
        carried_in_quantity=_quantity(
            balance.carried_in_quantity, "carried-in quantity"
        ),
        reserved_quantity=_quantity(balance.reserved_quantity, "reserved quantity"),
        used_quantity=_quantity(balance.used_quantity, "used quantity"),
        expired_quantity=_quantity(balance.expired_quantity, "expired quantity"),
        transferred_quantity=_quantity(
            balance.transferred_quantity, "transferred quantity"
        ),
        written_off_quantity=_quantity(
            balance.written_off_quantity, "written-off quantity"
        ),
        available_quantity=_quantity(
            balance.available_quantity, "available quantity"
        ),
        buckets=tuple(views),
    )


def _transactions(
    session: Session, balance_id: uuid.UUID
) -> list[nc_leave_transaction]:
    return list(
        session.scalars(
            select(nc_leave_transaction)
            .join(
                nc_leave_balance_bucket,
                nc_leave_balance_bucket.leave_balance_bucket_id
                == nc_leave_transaction.leave_balance_bucket_id,
            )
            .where(nc_leave_balance_bucket.leave_balance_id == balance_id)
        ).all()
    )


def _transactions_by_bucket(
    rows: list[nc_leave_transaction],
) -> dict[uuid.UUID, list[nc_leave_transaction]]:
    grouped: dict[uuid.UUID, list[nc_leave_transaction]] = defaultdict(list)
    for row in rows:
        grouped[row.leave_balance_bucket_id].append(row)
    return grouped


def _effective_credit(
    bucket: nc_leave_balance_bucket,
    rows: list[nc_leave_transaction] | tuple[nc_leave_transaction, ...],
) -> Decimal:
    """Net of the opening credit and reversals of that same row.

    ``original_quantity`` identifies the opening credit. It is not a
    substitute when that row is absent.
    """

    opening = _opening_credit(bucket, rows)
    original = _quantity(bucket.original_quantity, "original quantity")
    net = _quantity(opening.credited_delta, "credited delta")
    for row in rows:
        if row.entry_type != "reversal":
            continue
        amount = _quantity(row.credited_delta, "credited delta")
        if amount == ZERO:
            continue
        if row.reverses_transaction_id != opening.leave_transaction_id:
            raise BalanceConsistencyError(
                "reversal does not reference the bucket's opening credit"
            )
        net += amount
    for row in rows:
        if row.entry_type == "reversal":
            continue
        if row.leave_transaction_id == opening.leave_transaction_id:
            continue
        if _quantity(row.credited_delta, "credited delta") == ZERO:
            continue
        raise BalanceConsistencyError(
            "credited movement does not match the bucket's opening credit"
        )
    if net < ZERO or net > original:
        raise BalanceConsistencyError(
            "credited movements are outside the bucket's original quantity"
        )
    return net


def _opening_credit(
    bucket: nc_leave_balance_bucket,
    rows: list[nc_leave_transaction] | tuple[nc_leave_transaction, ...],
) -> nc_leave_transaction:
    expected = _CREDIT_ENTRY.get(bucket.source)
    if expected is None:
        raise BalanceConsistencyError("bucket source is not a credit source")
    original = _quantity(bucket.original_quantity, "original quantity")
    matches = [
        row
        for row in rows
        if row.entry_type == expected
        and row.reverses_transaction_id is None
        and _quantity(row.credited_delta, "credited delta") == original
    ]
    if not matches:
        raise BalanceConsistencyError("credit ledger entry is missing")
    if len(matches) > 1:
        raise BalanceConsistencyError("bucket has more than one opening credit")
    return matches[0]


def _require_reversal_pairs(
    rows: list[nc_leave_transaction],
    by_id: dict[uuid.UUID, nc_leave_transaction],
) -> None:
    seen: set[uuid.UUID] = set()
    for row in rows:
        if row.entry_type != "reversal":
            continue
        target_id = row.reverses_transaction_id
        target = None if target_id is None else by_id.get(target_id)
        if target is None:
            raise BalanceConsistencyError(
                "reversal does not reference a ledger row for this balance"
            )
        if target_id in seen:
            raise BalanceConsistencyError(
                "a ledger movement is reversed more than once"
            )
        seen.add(target_id)
        if target.entry_type == "reversal":
            raise BalanceConsistencyError(
                "reversal does not reference the original movement"
            )
        if row.leave_balance_bucket_id != target.leave_balance_bucket_id:
            raise BalanceConsistencyError(
                "reversal bucket does not match the referenced movement"
            )
        for name in _DELTA_FIELDS:
            if _quantity(getattr(row, name), name) != -_quantity(
                getattr(target, name), name
            ):
                raise BalanceConsistencyError(
                    "reversal deltas are not the opposite of the referenced movement"
                )


def _require_ledger_components(
    balance: nc_leave_balance, rows: list[nc_leave_transaction]
) -> None:
    for component, delta_name in _LEDGER_COMPONENTS:
        amounts = [
            _quantity(getattr(row, delta_name), delta_name) for row in rows
        ]
        if not amounts or all(amount == ZERO for amount in amounts):
            continue
        if sum(amounts, ZERO) != _quantity(getattr(balance, component), component):
            raise BalanceConsistencyError(
                f"{component} does not match the ledger movements"
            )


def _effective_available(
    bucket: nc_leave_balance_bucket,
    rows: list[nc_leave_transaction] | tuple[nc_leave_transaction, ...],
) -> Decimal:
    """Quantity this bucket can still fund.

    Effective credit is the opening credit net of reversals of that row.
    Consumed quantity is reserved, used, expired, transferred, and written
    off. The result is that remainder, and it is also capped by the
    generated column ``original_quantity`` minus the same components.
    """

    consumed = ZERO
    for name in _COMPONENTS:
        consumed += _quantity(getattr(bucket, name), name)
    remaining = _effective_credit(bucket, rows) - consumed
    generated = _quantity(bucket.available_quantity, "available quantity")
    if remaining > generated:
        remaining = generated
    if remaining < ZERO:
        return ZERO
    return remaining


def _plan_slices(
    buckets: list[tuple[nc_leave_balance_bucket, Decimal]],
    leave_date: date,
    planned: dict[uuid.UUID, Decimal],
) -> list[tuple[nc_leave_balance_bucket, Decimal]]:
    remaining = SESSION_QUANTITY
    slices: list[tuple[nc_leave_balance_bucket, Decimal]] = []
    for bucket, effective_available in buckets:
        if bucket.credit_date > leave_date:
            continue
        available = effective_available - planned[bucket.leave_balance_bucket_id]
        if available <= ZERO:
            continue
        take = available if available < remaining else remaining
        slices.append((bucket, take))
        planned[bucket.leave_balance_bucket_id] += take
        remaining -= take
        if remaining == ZERO:
            return slices
    raise InsufficientBalance("insufficient available quantity")


def _existing_allocations(
    session: Session,
    days: list[nc_leave_request_day],
    cycle: int,
) -> tuple[nc_leave_allocation, ...] | None:
    day_ids = [day.leave_request_day_id for day in days]
    rows = list(
        session.scalars(
            select(nc_leave_allocation).where(
                nc_leave_allocation.leave_request_day_id.in_(day_ids),
                nc_leave_allocation.reservation_cycle == cycle,
            )
        ).all()
    )
    if not rows:
        return None
    by_day: dict[uuid.UUID, list[nc_leave_allocation]] = defaultdict(list)
    for row in rows:
        by_day[row.leave_request_day_id].append(row)
    if set(by_day) != set(day_ids):
        raise BalanceConsistencyError(
            "reservation allocations do not cover every session"
        )
    ordered: list[nc_leave_allocation] = []
    for day in days:
        allocations = by_day[day.leave_request_day_id]
        total = ZERO
        for allocation in _sort_allocations(session, allocations):
            total += _quantity(allocation.quantity, "allocation quantity")
            ordered.append(allocation)
        if total != SESSION_QUANTITY:
            raise BalanceConsistencyError(
                "reservation allocations do not equal the session quantity"
            )
    return tuple(ordered)


def _sort_allocations(
    session: Session,
    allocations: list[nc_leave_allocation],
) -> list[nc_leave_allocation]:
    def key(allocation: nc_leave_allocation) -> tuple[date, uuid.UUID]:
        bucket = session.get(
            nc_leave_balance_bucket, allocation.leave_balance_bucket_id
        )
        if bucket is None:
            raise BalanceConsistencyError("allocation bucket does not exist")
        return bucket.credit_date, bucket.leave_balance_bucket_id

    return sorted(allocations, key=key)


def _require_posted_reservations(
    session: Session,
    allocations: tuple[nc_leave_allocation, ...],
    cycle: int,
) -> None:
    for allocation in allocations:
        key = _reservation_key(
            allocation.leave_request_day_id,
            cycle,
            allocation.leave_balance_bucket_id,
        )
        posted = session.scalar(
            select(nc_leave_transaction).where(
                nc_leave_transaction.idempotency_key == key
            )
        )
        if posted is None:
            raise BalanceConsistencyError("reservation ledger row is missing")
        if _quantity(posted.reserved_delta, "reserved delta") != _quantity(
            allocation.quantity, "allocation quantity"
        ):
            raise BalanceConsistencyError(
                "reservation ledger row does not match the allocation"
            )
        if posted.entry_type != "reservation":
            raise BalanceConsistencyError("reservation ledger row has another entry")


def _request_days(
    session: Session, request: nc_leave_request
) -> list[nc_leave_request_day]:
    return list(
        session.scalars(
            select(nc_leave_request_day)
            .where(
                nc_leave_request_day.leave_request_code == request.leave_request_code
            )
            .order_by(
                nc_leave_request_day.leave_date,
                nc_leave_request_day.session,
            )
        ).all()
    )


def _find_snapshot(
    session: Session,
    job_code: uuid.UUID,
    type_code: str,
    leave_year: int,
    *,
    lock: bool,
) -> nc_leave_balance | None:
    statement = select(nc_leave_balance).where(
        nc_leave_balance.job_code == job_code,
        nc_leave_balance.type_code == type_code,
        nc_leave_balance.leave_year == leave_year,
    )
    if lock and _postgresql(session):
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def _select_buckets(
    session: Session,
    balance_id: uuid.UUID,
    *,
    through: date,
    lock: bool,
) -> list[nc_leave_balance_bucket]:
    statement = (
        select(nc_leave_balance_bucket)
        .where(
            nc_leave_balance_bucket.leave_balance_id == balance_id,
            nc_leave_balance_bucket.available_quantity > ZERO,
            nc_leave_balance_bucket.credit_date <= through,
        )
        .order_by(
            nc_leave_balance_bucket.credit_date,
            nc_leave_balance_bucket.leave_balance_bucket_id,
        )
    )
    if lock and _postgresql(session):
        statement = statement.with_for_update()
    return list(session.scalars(statement).all())


def _fundable_buckets(
    session: Session,
    balance_id: uuid.UUID,
    *,
    through: date,
    lock: bool,
) -> list[tuple[nc_leave_balance_bucket, Decimal]]:
    """FIFO buckets whose effective credit can still fund a reservation.

    The query keeps the generated-column filter and the FIFO lock order.
    A reversed credit still has generated availability, so the effective
    amount is applied after the lock.
    """

    grouped = _transactions_by_bucket(_transactions(session, balance_id))
    fundable: list[tuple[nc_leave_balance_bucket, Decimal]] = []
    for bucket in _select_buckets(
        session, balance_id, through=through, lock=lock
    ):
        session.refresh(bucket)
        amount = _effective_available(
            bucket, grouped.get(bucket.leave_balance_bucket_id, ())
        )
        if amount > ZERO:
            fundable.append((bucket, amount))
    return fundable


def _all_buckets(
    session: Session, balance_id: uuid.UUID
) -> list[nc_leave_balance_bucket]:
    return list(
        session.scalars(
            select(nc_leave_balance_bucket)
            .where(nc_leave_balance_bucket.leave_balance_id == balance_id)
            .order_by(
                nc_leave_balance_bucket.credit_date,
                nc_leave_balance_bucket.leave_balance_bucket_id,
            )
        ).all()
    )


def _require_same_owner(
    balance: nc_leave_balance, buckets: list[nc_leave_balance_bucket]
) -> None:
    for bucket in buckets:
        if (
            bucket.leave_balance_id != balance.leave_balance_id
            or bucket.job_code != balance.job_code
            or bucket.leave_type_id != balance.leave_type_id
            or bucket.type_code != balance.type_code
            or bucket.leave_year != balance.leave_year
        ):
            raise BalanceConsistencyError("bucket does not match its balance snapshot")


def _require_employee(session: Session, job_code: uuid.UUID) -> None:
    if type(job_code) is not uuid.UUID:
        raise BalanceReferenceError("job_code must be a UUID")
    if session.get(nc_EmployeeDetails, job_code) is None:
        raise BalanceReferenceError("employee does not exist")


def _require_year(leave_year: int) -> None:
    if (
        type(leave_year) is not int
        or leave_year < MIN_LEAVE_YEAR
        or leave_year > MAX_LEAVE_YEAR
    ):
        raise BalanceError("leave year is not valid")


def _require_type_code(type_code: str) -> None:
    if type_code not in _TYPE_CODES:
        raise BalanceError("leave type is not valid")


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _reservation_key(day_id: uuid.UUID, cycle: int, bucket_id: uuid.UUID) -> str:
    return f"reserve:{day_id}:{cycle}:{bucket_id}"


def _quantity(value: object, name: str) -> Decimal:
    if type(value) is Decimal and value.is_finite():
        return value
    raise BalanceConsistencyError(f"{name} must be a finite Decimal")
