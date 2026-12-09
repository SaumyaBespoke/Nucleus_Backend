"""Append-only leave ledger.

Every accepted movement inserts one ``nc_leave_transaction`` row. A
correction inserts a ``reversal`` row. This module never updates or deletes
a ledger row.

The implementation plan assigns this module the snapshot and bucket
quantities that correspond to the new row. ``original_quantity`` is
immutable and is not a delta target. ``credited_delta`` moves
``credited_quantity`` on the snapshot. ``carry_forward_in``, and a reversal
of one, also moves ``carried_in_quantity``. The other five deltas move the
same component on the named bucket and on its snapshot.

The caller owns the database transaction. A successful post releases only
its own savepoint. It does not commit or roll back the caller's transaction.
A repeated idempotency key returns the existing row and does not apply the
movement again.
"""

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_request import (
    nc_leave_cancellation,
    nc_leave_cancellation_day,
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user

ZERO = Decimal("0.0000")
_MAX_ABS = Decimal("9999.9999")
_IDEMPOTENCY_CONSTRAINT = "uq_nc_leave_transaction_idempotency"
_ENTRY_TYPES = (
    "upfront_credit",
    "monthly_accrual",
    "carry_forward_in",
    "carry_forward_out",
    "reservation",
    "reservation_release",
    "usage",
    "restoration",
    "expiry",
    "hr_adjustment",
    "reversal",
    "encashment",
)
_CREDIT_SOURCES = {
    "upfront_credit": "upfront",
    "monthly_accrual": "monthly_accrual",
    "carry_forward_in": "carry_forward",
}
_ALLOCATION_TYPES = frozenset(
    {"reservation", "reservation_release", "usage", "restoration"}
)
_ACTOR_KINDS = frozenset({"system", "employee", "manager", "hr"})
_DELTA_FIELDS = (
    "credited_delta",
    "reserved_delta",
    "used_delta",
    "expired_delta",
    "transferred_delta",
    "written_off_delta",
)


class LedgerError(ValueError):
    """The movement was refused and no ledger row was added."""


class LedgerConflict(LedgerError):
    """The idempotency key already identifies a different movement."""


@dataclass(frozen=True)
class LedgerPost:
    """One requested ledger movement.

    Identity fields are copied from the named bucket. Callers do not supply
    a separate job code, leave type, or leave year.
    """

    entry_type: str
    idempotency_key: str
    leave_balance_bucket_id: uuid.UUID
    actor_kind: str
    actor_user_id: uuid.UUID | None = None
    credited_delta: Decimal = ZERO
    reserved_delta: Decimal = ZERO
    used_delta: Decimal = ZERO
    expired_delta: Decimal = ZERO
    transferred_delta: Decimal = ZERO
    written_off_delta: Decimal = ZERO
    reason: str | None = None
    leave_allocation_id: uuid.UUID | None = None
    leave_request_action_id: uuid.UUID | None = None
    leave_request_code: uuid.UUID | None = None
    leave_request_day_id: uuid.UUID | None = None
    leave_cancellation_id: uuid.UUID | None = None
    leave_cancellation_day_id: uuid.UUID | None = None
    reverses_transaction_id: uuid.UUID | None = None


def post_transaction(session: Session, post: LedgerPost) -> nc_leave_transaction:
    """Append ``post`` or return the row that already used its key.

    The snapshot and the mutable bucket components change only when a new
    row is inserted. A matching repeat does not move them again.
    """

    _validate_shape(post)
    balance, bucket = _lock_balance_and_bucket(session, post.leave_balance_bucket_id)
    existing = _existing(session, post.idempotency_key)
    if existing is not None:
        return _same_or_conflict(existing, post, bucket)
    _validate_references(session, post, bucket)
    try:
        projection = _projection(session, post, balance, bucket)
    except LedgerConflict:
        raise
    except LedgerError:
        raced = _existing(session, post.idempotency_key)
        if raced is None:
            raise
        return _same_or_conflict(raced, post, bucket)
    raced = _existing(session, post.idempotency_key)
    if raced is not None:
        return _same_or_conflict(raced, post, bucket)
    row = _new_row(post, bucket)
    try:
        with session.begin_nested():
            session.add(row)
            _assign(balance, bucket, projection)
            session.flush((row, balance, bucket))
    except IntegrityError as exc:
        if row in session:
            session.expunge(row)
        session.expire(balance)
        session.expire(bucket)
        if not _idempotency_violation(exc):
            raise
        winner = _existing(session, post.idempotency_key)
        if winner is None:
            raise
        return _same_or_conflict(winner, post, bucket)
    return row


def reverse_transaction(
    session: Session,
    *,
    transaction_id: uuid.UUID,
    idempotency_key: str,
    actor_kind: str,
    actor_user_id: uuid.UUID | None = None,
    reason: str | None = None,
    leave_request_action_id: uuid.UUID | None = None,
    leave_cancellation_id: uuid.UUID | None = None,
    leave_cancellation_day_id: uuid.UUID | None = None,
) -> nc_leave_transaction:
    """Append the opposite of an existing ledger row.

    The original row is not modified. A correcting action or cancellation
    may be attached. The bucket, allocation, and request references are
    copied from the original movement.
    """

    if type(transaction_id) is not uuid.UUID:
        raise LedgerError("transaction_id must be a UUID")
    original = session.get(nc_leave_transaction, transaction_id)
    if original is None:
        raise LedgerError("referenced transaction does not exist")
    return post_transaction(
        session,
        LedgerPost(
            entry_type="reversal",
            idempotency_key=idempotency_key,
            leave_balance_bucket_id=original.leave_balance_bucket_id,
            actor_kind=actor_kind,
            actor_user_id=actor_user_id,
            credited_delta=-_stored(original.credited_delta),
            reserved_delta=-_stored(original.reserved_delta),
            used_delta=-_stored(original.used_delta),
            expired_delta=-_stored(original.expired_delta),
            transferred_delta=-_stored(original.transferred_delta),
            written_off_delta=-_stored(original.written_off_delta),
            reason=reason,
            leave_allocation_id=original.leave_allocation_id,
            leave_request_action_id=leave_request_action_id,
            leave_request_code=original.leave_request_code,
            leave_request_day_id=original.leave_request_day_id,
            leave_cancellation_id=leave_cancellation_id,
            leave_cancellation_day_id=leave_cancellation_day_id,
            reverses_transaction_id=original.leave_transaction_id,
        ),
    )


def _validate_shape(post: LedgerPost) -> None:
    if type(post) is not LedgerPost:
        raise LedgerError("post must be a LedgerPost")
    if type(post.entry_type) is not str or post.entry_type not in _ENTRY_TYPES:
        raise LedgerError("entry_type is not a leave transaction type")
    if (
        type(post.idempotency_key) is not str
        or post.idempotency_key == ""
        or len(post.idempotency_key) > 150
    ):
        raise LedgerError(
            "idempotency_key must be a non-empty string of at most 150 characters"
        )
    _uuid(post.leave_balance_bucket_id, "leave_balance_bucket_id", required=True)
    if type(post.actor_kind) is not str or post.actor_kind not in _ACTOR_KINDS:
        raise LedgerError("actor_kind is not valid")
    if post.actor_kind == "system":
        if post.actor_user_id is not None:
            raise LedgerError("a system transaction has no actor user")
    elif post.actor_user_id is None:
        raise LedgerError(f"a {post.actor_kind} transaction requires an actor user")
    else:
        _uuid(post.actor_user_id, "actor_user_id", required=True)
    deltas = {name: _delta(getattr(post, name), name) for name in _DELTA_FIELDS}
    if all(amount == ZERO for amount in deltas.values()):
        raise LedgerError("at least one transaction delta must be non-zero")
    _validate_reason(post)
    _validate_entry_deltas(post.entry_type, deltas)
    if post.entry_type == "hr_adjustment" and post.actor_kind != "hr":
        raise LedgerError("an HR adjustment requires actor_kind hr")
    if post.entry_type == "encashment" and post.actor_kind != "hr":
        raise LedgerError("an encashment requires actor_kind hr")
    for name in (
        "leave_allocation_id",
        "leave_request_action_id",
        "leave_request_code",
        "leave_request_day_id",
        "leave_cancellation_id",
        "leave_cancellation_day_id",
        "reverses_transaction_id",
    ):
        _uuid(getattr(post, name), name, required=False)
    if post.entry_type in _ALLOCATION_TYPES and post.leave_allocation_id is None:
        raise LedgerError(f"{post.entry_type} requires leave_allocation_id")
    if post.entry_type == "reversal" and post.reverses_transaction_id is None:
        raise LedgerError("a reversal requires reverses_transaction_id")
    if post.entry_type != "reversal" and post.reverses_transaction_id is not None:
        raise LedgerError("only a reversal may reference another transaction")


def _validate_reason(post: LedgerPost) -> None:
    required = post.entry_type in ("hr_adjustment", "encashment") or (
        post.entry_type == "reversal" and post.actor_kind == "hr"
    )
    if post.reason is None:
        if required:
            raise LedgerError("reason is required")
        return
    if type(post.reason) is not str or len(post.reason) > 500 or post.reason.strip() == "":
        raise LedgerError("reason must be a non-blank string of at most 500 characters")


def _validate_entry_deltas(entry_type: str, deltas: dict[str, Decimal]) -> None:
    credited = deltas["credited_delta"]
    reserved = deltas["reserved_delta"]
    used = deltas["used_delta"]
    expired = deltas["expired_delta"]
    transferred = deltas["transferred_delta"]
    written_off = deltas["written_off_delta"]
    if entry_type in _CREDIT_SOURCES or (
        entry_type == "hr_adjustment" and credited > ZERO
    ):
        _only(deltas, credited_delta=credited)
        if credited <= ZERO:
            raise LedgerError(f"{entry_type} requires a positive credited_delta")
        return
    if entry_type == "carry_forward_out":
        _only(deltas, transferred_delta=transferred)
        if transferred <= ZERO:
            raise LedgerError("carry_forward_out requires a positive transferred_delta")
        return
    if entry_type == "reservation":
        _only(deltas, reserved_delta=reserved)
        if reserved <= ZERO:
            raise LedgerError("reservation requires a positive reserved_delta")
        return
    if entry_type == "reservation_release":
        _only(deltas, reserved_delta=reserved, expired_delta=expired)
        if reserved >= ZERO:
            raise LedgerError("reservation_release requires a negative reserved_delta")
        if expired not in (ZERO, -reserved):
            raise LedgerError(
                "reservation_release expired_delta must be zero or the released magnitude"
            )
        return
    if entry_type == "usage":
        _only(deltas, reserved_delta=reserved, used_delta=used)
        if reserved >= ZERO or used != -reserved:
            raise LedgerError(
                "usage requires reserved_delta and used_delta of equal opposite magnitude"
            )
        return
    if entry_type == "restoration":
        _only(deltas, used_delta=used, expired_delta=expired)
        if used >= ZERO:
            raise LedgerError("restoration requires a negative used_delta")
        if expired not in (ZERO, -used):
            raise LedgerError(
                "restoration expired_delta must be zero or the restored magnitude"
            )
        return
    if entry_type == "encashment":
        # Pending encashment marked as encashed by an HR Admin: the days leave the balance.
        _only(deltas, written_off_delta=written_off)
        if written_off <= ZERO:
            raise LedgerError("encashment requires a positive written_off_delta")
        return
    if entry_type == "expiry":
        _only(deltas, expired_delta=expired)
        if expired <= ZERO:
            raise LedgerError("expiry requires a positive expired_delta")
        return
    if entry_type == "hr_adjustment":
        _only(deltas, written_off_delta=written_off)
        if written_off <= ZERO:
            raise LedgerError(
                "a negative HR adjustment requires a positive written_off_delta"
            )
        return
    if entry_type == "reversal":
        return
    raise LedgerError("entry_type is not a leave transaction type")


def _only(deltas: dict[str, Decimal], **allowed: Decimal) -> None:
    for name, amount in deltas.items():
        if name not in allowed and amount != ZERO:
            raise LedgerError(f"{name} must be zero for this entry type")


def _validate_references(
    session: Session,
    post: LedgerPost,
    bucket: nc_leave_balance_bucket,
) -> None:
    balance = session.get(nc_leave_balance, bucket.leave_balance_id)
    if balance is None or not _same_owner(balance, bucket):
        raise LedgerError("bucket does not match its balance snapshot")
    if post.actor_user_id is not None and session.get(nc_user, post.actor_user_id) is None:
        raise LedgerError("actor user does not exist")
    allocation = _optional_row(
        session, nc_leave_allocation, post.leave_allocation_id, "leave allocation"
    )
    request = _optional_row(
        session, nc_leave_request, post.leave_request_code, "leave request"
    )
    day = _optional_row(
        session, nc_leave_request_day, post.leave_request_day_id, "leave request day"
    )
    action = _optional_row(
        session,
        nc_leave_request_action,
        post.leave_request_action_id,
        "leave request action",
    )
    cancellation = _optional_row(
        session, nc_leave_cancellation, post.leave_cancellation_id, "leave cancellation"
    )
    cancellation_day = _optional_row(
        session,
        nc_leave_cancellation_day,
        post.leave_cancellation_day_id,
        "leave cancellation day",
    )
    _validate_reference_chain(
        session,
        bucket,
        allocation=allocation,
        request=request,
        day=day,
        action=action,
        cancellation=cancellation,
        cancellation_day=cancellation_day,
    )
    if post.entry_type in _CREDIT_SOURCES:
        if bucket.source != _CREDIT_SOURCES[post.entry_type]:
            raise LedgerError("bucket source does not match the credit entry")
        if post.credited_delta != _stored(bucket.original_quantity):
            raise LedgerError("credited_delta must equal the bucket original quantity")
    if post.entry_type == "hr_adjustment" and post.credited_delta > ZERO:
        if bucket.source != "hr_adjustment":
            raise LedgerError("a positive HR adjustment posts against an adjustment bucket")
        if post.credited_delta != _stored(bucket.original_quantity):
            raise LedgerError("credited_delta must equal the bucket original quantity")
    if post.entry_type == "reservation_release":
        _require_expiry_pairing(
            post.expired_delta,
            -post.reserved_delta,
            releases_expire(session, bucket),
            "reservation_release",
        )
    if post.entry_type == "restoration":
        _require_expiry_pairing(
            post.expired_delta,
            -post.used_delta,
            releases_expire(session, bucket),
            "restoration",
        )
    if post.entry_type != "reversal":
        return
    original = session.get(nc_leave_transaction, post.reverses_transaction_id)
    if original is None:
        raise LedgerError("referenced transaction does not exist")
    if original.leave_balance_bucket_id != bucket.leave_balance_bucket_id:
        raise LedgerError("a reversal must use the referenced transaction's bucket")
    for name in _DELTA_FIELDS:
        if getattr(post, name) != -_stored(getattr(original, name)):
            raise LedgerError(
                "reversal deltas must be the opposite of the referenced transaction"
            )
    if post.leave_allocation_id != original.leave_allocation_id:
        raise LedgerError("a reversal must keep the referenced allocation")
    if post.leave_request_code != original.leave_request_code:
        raise LedgerError("a reversal must keep the referenced request")
    if post.leave_request_day_id != original.leave_request_day_id:
        raise LedgerError("a reversal must keep the referenced request day")


def _validate_reference_chain(
    session: Session,
    bucket: nc_leave_balance_bucket,
    *,
    allocation: nc_leave_allocation | None,
    request: nc_leave_request | None,
    day: nc_leave_request_day | None,
    action: nc_leave_request_action | None,
    cancellation: nc_leave_cancellation | None,
    cancellation_day: nc_leave_cancellation_day | None,
) -> None:
    """Refuse a partial or crossed audit chain.

    Each foreign key stays optional. A child that is supplied must name the
    parent it belongs to, and that parent must be the same row the allocation
    and request already identify.
    """

    allocation_day = None
    if allocation is not None:
        if allocation.leave_balance_bucket_id != bucket.leave_balance_bucket_id:
            raise LedgerError("leave allocation belongs to a different bucket")
        allocation_day = session.get(
            nc_leave_request_day, allocation.leave_request_day_id
        )
        if allocation_day is None:
            raise LedgerError("leave allocation request day does not exist")
    if request is not None and allocation_day is not None:
        if allocation_day.leave_request_code != request.leave_request_code:
            raise LedgerError("allocation request day belongs to a different request")
    if day is not None and allocation is not None:
        if day.leave_request_day_id != allocation.leave_request_day_id:
            raise LedgerError("leave request day does not match the allocation")
    if day is not None and request is not None:
        if day.leave_request_code != request.leave_request_code:
            raise LedgerError("leave request day belongs to a different request")
    if day is not None and request is None:
        raise LedgerError("leave request day requires its leave request")
    if action is not None and request is not None:
        if action.leave_request_code != request.leave_request_code:
            raise LedgerError("leave request action belongs to a different request")
    if action is not None and request is None:
        raise LedgerError("leave request action requires its leave request")
    if cancellation is not None and request is not None:
        if cancellation.leave_request_code != request.leave_request_code:
            raise LedgerError("leave cancellation belongs to a different request")
    if cancellation is not None and request is None:
        raise LedgerError("leave cancellation requires its leave request")
    if cancellation is not None and allocation_day is not None:
        if cancellation.leave_request_code != allocation_day.leave_request_code:
            raise LedgerError("leave cancellation does not match the allocation request")
    if cancellation_day is not None and cancellation is not None:
        if cancellation_day.leave_cancellation_id != cancellation.leave_cancellation_id:
            raise LedgerError("cancellation day belongs to a different cancellation")
    if cancellation_day is not None and cancellation is None:
        raise LedgerError("cancellation day requires its cancellation")
    if cancellation_day is not None and day is not None:
        if cancellation_day.leave_request_day_id != day.leave_request_day_id:
            raise LedgerError("cancellation day belongs to a different request day")
    if cancellation_day is not None and day is None:
        raise LedgerError("cancellation day requires its request day")
    if cancellation_day is not None and allocation is not None:
        if cancellation_day.leave_request_day_id != allocation.leave_request_day_id:
            raise LedgerError("cancellation day does not match the allocation")


def closed_bucket_carries_forward(session: Session, bucket: nc_leave_balance_bucket) -> bool:
    """A bucket whose leave year is closed and whose type carries everything forward.

    Under the HR policy effective 1 September 2026 Earned Leave never expires: days released
    or restored on such a bucket after year-end are carried into the next leave year (see
    ``services.leave.year_end_service.carry_released_quantity``) instead of expiring.
    """
    if bucket.expiry_processed_at is None:
        return False
    from models.leave_policy import nc_leave_type

    leave_type = session.get(nc_leave_type, bucket.leave_type_id)
    return (
        leave_type is not None
        and leave_type.allow_carry_forward is True
        and leave_type.expires_at_leave_year_end is False
    )


def releases_expire(session: Session, bucket: nc_leave_balance_bucket) -> bool:
    """Whether a release or restoration on ``bucket`` must expire the released quantity."""
    return bucket.expiry_processed_at is not None and not closed_bucket_carries_forward(session, bucket)


def _require_expiry_pairing(
    expired_delta: Decimal,
    magnitude: Decimal,
    expiry_processed: bool,
    entry_type: str,
) -> None:
    expected = magnitude if expiry_processed else ZERO
    if expired_delta != expected:
        raise LedgerError(
            f"{entry_type} expired_delta does not match the bucket expiry state"
        )


def _projection(
    session: Session,
    post: LedgerPost,
    balance: nc_leave_balance,
    bucket: nc_leave_balance_bucket,
) -> dict[str, dict[str, Decimal]]:
    _require_available_credit_reversal(session, post, bucket)
    credited = _stored(balance.credited_quantity) + post.credited_delta
    carried_in = _stored(balance.carried_in_quantity) + _carried_delta(session, post)
    bucket_values = {
        "reserved_quantity": _stored(bucket.reserved_quantity) + post.reserved_delta,
        "used_quantity": _stored(bucket.used_quantity) + post.used_delta,
        "expired_quantity": _stored(bucket.expired_quantity) + post.expired_delta,
        "transferred_quantity": (
            _stored(bucket.transferred_quantity) + post.transferred_delta
        ),
        "written_off_quantity": (
            _stored(bucket.written_off_quantity) + post.written_off_delta
        ),
    }
    snapshot_values = {
        "credited_quantity": credited,
        "reserved_quantity": _stored(balance.reserved_quantity) + post.reserved_delta,
        "used_quantity": _stored(balance.used_quantity) + post.used_delta,
        "expired_quantity": _stored(balance.expired_quantity) + post.expired_delta,
        "transferred_quantity": (
            _stored(balance.transferred_quantity) + post.transferred_delta
        ),
        "written_off_quantity": (
            _stored(balance.written_off_quantity) + post.written_off_delta
        ),
        "carried_in_quantity": carried_in,
    }
    if post.credited_delta > ZERO:
        originals = session.scalars(
            select(nc_leave_balance_bucket.original_quantity).where(
                nc_leave_balance_bucket.leave_balance_id == balance.leave_balance_id
            )
        ).all()
        original_total = sum((_stored(value) for value in originals), ZERO)
        if credited > original_total:
            raise LedgerError(
                "credited quantity would exceed the buckets' original quantity"
            )
    _require_components(
        "bucket",
        _stored(bucket.original_quantity),
        bucket_values,
    )
    _require_components("snapshot", credited, snapshot_values)
    if carried_in < ZERO or carried_in > credited:
        raise LedgerError("carried-in quantity must stay within credited quantity")
    return {"bucket": bucket_values, "snapshot": snapshot_values}


def _require_available_credit_reversal(
    session: Session,
    post: LedgerPost,
    bucket: nc_leave_balance_bucket,
) -> None:
    """A credit reversal is the whole original credit, still untouched.

    Reserved, used, expired, transferred, and written-off quantity on that
    bucket means part of the credit has already moved. Another bucket's
    remaining credit does not make this reversal safe.
    """

    if post.entry_type != "reversal" or post.credited_delta >= ZERO:
        return
    root = _root_entry_type(session, post.reverses_transaction_id)
    if root not in _CREDIT_SOURCES and root != "hr_adjustment":
        return
    consumed = (
        _stored(bucket.reserved_quantity),
        _stored(bucket.used_quantity),
        _stored(bucket.expired_quantity),
        _stored(bucket.transferred_quantity),
        _stored(bucket.written_off_quantity),
    )
    if any(amount > ZERO for amount in consumed):
        raise LedgerError(
            "a credit reversal requires the full credited amount to remain available"
        )


def _carried_delta(session: Session, post: LedgerPost) -> Decimal:
    source = post.entry_type
    if source == "reversal":
        source = _root_entry_type(session, post.reverses_transaction_id)
    if source == "carry_forward_in":
        return post.credited_delta
    return ZERO


def _root_entry_type(session: Session, transaction_id: uuid.UUID) -> str:
    seen: set[uuid.UUID] = set()
    current_id = transaction_id
    while True:
        if current_id in seen:
            raise LedgerError("reversal cycle")
        seen.add(current_id)
        current = session.get(nc_leave_transaction, current_id)
        if current is None:
            raise LedgerError("referenced transaction does not exist")
        if current.entry_type != "reversal":
            return current.entry_type
        if current.reverses_transaction_id is None:
            raise LedgerError("referenced reversal has no target")
        current_id = current.reverses_transaction_id


def _require_components(
    label: str,
    total: Decimal,
    components: dict[str, Decimal],
) -> None:
    if total < ZERO:
        raise LedgerError(f"{label} credited quantity cannot be negative")
    consumed = ZERO
    for name, amount in components.items():
        if name in ("credited_quantity", "carried_in_quantity"):
            continue
        if amount < ZERO:
            raise LedgerError(f"{label} {name} cannot be negative")
        consumed += amount
    if total < consumed:
        raise LedgerError(f"{label} components would exceed the remaining quantity")


def _assign(
    balance: nc_leave_balance,
    bucket: nc_leave_balance_bucket,
    projection: dict[str, dict[str, Decimal]],
) -> None:
    for name, amount in projection["bucket"].items():
        setattr(bucket, name, amount)
    for name, amount in projection["snapshot"].items():
        setattr(balance, name, amount)


def _new_row(
    post: LedgerPost, bucket: nc_leave_balance_bucket
) -> nc_leave_transaction:
    return nc_leave_transaction(
        job_code=bucket.job_code,
        leave_type_id=bucket.leave_type_id,
        type_code=bucket.type_code,
        leave_year=bucket.leave_year,
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        leave_allocation_id=post.leave_allocation_id,
        leave_request_action_id=post.leave_request_action_id,
        leave_request_code=post.leave_request_code,
        leave_request_day_id=post.leave_request_day_id,
        leave_cancellation_id=post.leave_cancellation_id,
        leave_cancellation_day_id=post.leave_cancellation_day_id,
        reverses_transaction_id=post.reverses_transaction_id,
        actor_user_id=post.actor_user_id,
        actor_kind=post.actor_kind,
        entry_type=post.entry_type,
        credited_delta=post.credited_delta,
        reserved_delta=post.reserved_delta,
        used_delta=post.used_delta,
        expired_delta=post.expired_delta,
        transferred_delta=post.transferred_delta,
        written_off_delta=post.written_off_delta,
        reason=post.reason,
        idempotency_key=post.idempotency_key,
    )


def _lock_balance_and_bucket(
    session: Session, bucket_id: uuid.UUID
) -> tuple[nc_leave_balance, nc_leave_balance_bucket]:
    balance_id = session.scalar(
        select(nc_leave_balance_bucket.leave_balance_id).where(
            nc_leave_balance_bucket.leave_balance_bucket_id == bucket_id
        )
    )
    if balance_id is None:
        raise LedgerError("leave balance bucket does not exist")
    balance = _lock(session, nc_leave_balance, nc_leave_balance.leave_balance_id, balance_id)
    bucket = _lock(
        session,
        nc_leave_balance_bucket,
        nc_leave_balance_bucket.leave_balance_bucket_id,
        bucket_id,
    )
    if balance is None or bucket is None:
        raise LedgerError("leave balance bucket does not exist")
    if not _same_owner(balance, bucket):
        raise LedgerError("bucket does not match its balance snapshot")
    return balance, bucket


def _lock(session: Session, model, column, identity):
    statement = select(model).where(column == identity)
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def _existing(session: Session, key: str) -> nc_leave_transaction | None:
    return session.scalars(
        select(nc_leave_transaction).where(nc_leave_transaction.idempotency_key == key)
    ).one_or_none()


def _same_or_conflict(
    existing: nc_leave_transaction,
    post: LedgerPost,
    bucket: nc_leave_balance_bucket,
) -> nc_leave_transaction:
    if _matches(existing, post, bucket):
        return existing
    raise LedgerConflict("idempotency key is already used by a different movement")


def _matches(
    existing: nc_leave_transaction,
    post: LedgerPost,
    bucket: nc_leave_balance_bucket,
) -> bool:
    identity = (
        existing.entry_type == post.entry_type
        and existing.idempotency_key == post.idempotency_key
        and existing.leave_balance_bucket_id == bucket.leave_balance_bucket_id
        and existing.job_code == bucket.job_code
        and existing.leave_type_id == bucket.leave_type_id
        and existing.type_code == bucket.type_code
        and existing.leave_year == bucket.leave_year
        and existing.actor_kind == post.actor_kind
        and existing.actor_user_id == post.actor_user_id
        and existing.reason == post.reason
        and existing.leave_allocation_id == post.leave_allocation_id
        and existing.leave_request_action_id == post.leave_request_action_id
        and existing.leave_request_code == post.leave_request_code
        and existing.leave_request_day_id == post.leave_request_day_id
        and existing.leave_cancellation_id == post.leave_cancellation_id
        and existing.leave_cancellation_day_id == post.leave_cancellation_day_id
        and existing.reverses_transaction_id == post.reverses_transaction_id
    )
    amounts = all(
        _stored(getattr(existing, name)) == getattr(post, name) for name in _DELTA_FIELDS
    )
    return identity and amounts


def _same_owner(balance: nc_leave_balance, bucket: nc_leave_balance_bucket) -> bool:
    return (
        balance.leave_balance_id == bucket.leave_balance_id
        and balance.job_code == bucket.job_code
        and balance.leave_type_id == bucket.leave_type_id
        and balance.type_code == bucket.type_code
        and balance.leave_year == bucket.leave_year
    )


def _optional_row(session: Session, model, identity: uuid.UUID | None, label: str):
    if identity is None:
        return None
    row = session.get(model, identity)
    if row is None:
        raise LedgerError(f"{label} does not exist")
    return row


def _idempotency_violation(exc: IntegrityError) -> bool:
    original = exc.orig
    diagnostic = getattr(original, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == _IDEMPOTENCY_CONSTRAINT:
        return True
    return "nc_leave_transaction.idempotency_key" in str(original)


def _delta(value: object, name: str) -> Decimal:
    amount = _money(value, name)
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, str) or exponent < -4 or abs(amount) > _MAX_ABS:
        raise LedgerError(f"{name} must fit NUMERIC(8, 4)")
    return amount


def _money(value: object, name: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite():
        raise LedgerError(f"{name} must be a finite Decimal")
    return value


def _stored(value: object) -> Decimal:
    if type(value) is Decimal and value.is_finite():
        return value
    raise LedgerError("stored quantity must be a finite Decimal")


def _uuid(value: object, name: str, *, required: bool) -> uuid.UUID | None:
    if value is None:
        if required:
            raise LedgerError(f"{name} is required")
        return None
    if type(value) is not uuid.UUID:
        raise LedgerError(f"{name} must be a UUID")
    return value
