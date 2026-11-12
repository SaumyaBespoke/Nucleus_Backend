"""Ledger posts against an isolated SQLite database.

PostgreSQL tests use ``postgres_engine`` from ``tests/conftest.py`` and
connect only to ``nucleus_alembic_scratch``. ``TestPostgresLedger`` uses one
rolled-back session. ``TestPostgresLedgerConcurrency`` gives each thread its
own connection and commits only inside schema ``leave_ledger_it``.
"""

import itertools
import threading
import time
import uuid
from datetime import date, datetime, timezone
from decimal import ROUND_DOWN, Decimal

import pytest
from sqlalchemy import create_engine, delete, event, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import models.employeeDetails  # noqa: F401
import models.leave_policy  # noqa: F401
from database import Base
from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_policy import nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_cancellation,
    nc_leave_cancellation_day,
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user
from services.leave import ledger
from services.leave.ledger import (
    ZERO,
    LedgerConflict,
    LedgerError,
    LedgerPost,
    post_transaction,
    reverse_transaction,
)

_CODES = itertools.count(1000)


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(element, compiler, **kwargs):
    return "JSON"


def _make_date(year, month, day):
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


def _trunc(value):
    if value is None:
        return None
    return int(Decimal(str(value)).to_integral_value(rounding=ROUND_DOWN))


def _btrim(value):
    if value is None:
        return None
    return str(value).strip()


@pytest.fixture(scope="session")
def engine():
    database = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    assert database.url.database != "nucleus"

    @event.listens_for(database, "connect")
    def _prepare(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")
        dbapi_connection.create_function("make_date", 3, _make_date)
        dbapi_connection.create_function("btrim", 1, _btrim)
        dbapi_connection.create_function("trunc", 1, _trunc)

    @event.listens_for(database, "before_cursor_execute", retval=True)
    def _rewrite_extract(
        _connection, _cursor, statement, parameters, _context, _executemany
    ):
        statement = statement.replace(
            "EXTRACT(YEAR FROM start_date)",
            "CAST(strftime('%Y', start_date) AS INTEGER)",
        )
        statement = statement.replace(
            "EXTRACT(YEAR FROM end_date)",
            "CAST(strftime('%Y', end_date) AS INTEGER)",
        )
        return statement, parameters

    tables = [
        Base.metadata.tables[name]
        for name in (
            "nc_user",
            "nc_employee_details",
            "nc_leave_policy",
            "nc_leave_type",
            "nc_leave_balance",
            "nc_leave_balance_bucket",
            "nc_leave_request",
            "nc_leave_request_day",
            "nc_leave_request_action",
            "nc_leave_cancellation",
            "nc_leave_cancellation_day",
            "nc_leave_allocation",
            "nc_leave_transaction",
        )
    ]
    Base.metadata.create_all(database, tables=tables)
    return database


@pytest.fixture
def db(engine):
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


def d(value: str) -> Decimal:
    return Decimal(value)


def _count(session: Session) -> int:
    return session.scalar(
        select(func.count()).select_from(nc_leave_transaction)
    )


class Books:
    """Employee, policy, and balance rows for one test."""

    def __init__(self, session: Session):
        self.session = session
        self.user = nc_user(
            user_code=next(_CODES),
            accessLevel=1,
            status=1,
            deleted=False,
        )
        self.hr_user = nc_user(
            user_code=next(_CODES),
            accessLevel=1,
            status=1,
            deleted=False,
        )
        session.add_all((self.user, self.hr_user))
        session.flush()
        self.employee = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=self.user.user_id,
            first_name="Ledger",
            deleted=False,
        )
        self.other_employee = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=self.hr_user.user_id,
            first_name="Other",
            deleted=False,
        )
        session.add_all((self.employee, self.other_employee))
        session.flush()
        self.policy = nc_leave_policy(
            version_number=next(_CODES),
            effective_from=date(2026, 1, 1),
            leave_year_start_month=1,
            leave_year_start_day=1,
            saturday_is_weekend=True,
            sunday_is_weekend=True,
            retroactive_window_days=7,
        )
        session.add(self.policy)
        session.flush()
        self.leave_type = nc_leave_type(
            leave_policy_id=self.policy.leave_policy_id,
            type_code="EL",
            display_name="Earned Leave",
            annual_entitlement=d("16.0000"),
            credit_method="monthly",
            prorate_for_new_joiner=False,
            credit_timing="month_end",
            allow_carry_forward=True,
            carry_forward_cap=d("30.0000"),
            expires_at_leave_year_end=True,
            is_paid=True,
            sort_order=3,
        )
        session.add(self.leave_type)
        session.flush()

    def balance(
        self,
        *,
        year: int = 2026,
        credited=ZERO,
        reserved=ZERO,
        used=ZERO,
        expired=ZERO,
        transferred=ZERO,
        written_off=ZERO,
        carried_in=ZERO,
    ) -> nc_leave_balance:
        row = nc_leave_balance(
            job_code=self.employee.job_code,
            leave_type_id=self.leave_type.leave_type_id,
            type_code="EL",
            leave_year=year,
            credited_quantity=credited,
            reserved_quantity=reserved,
            used_quantity=used,
            expired_quantity=expired,
            transferred_quantity=transferred,
            written_off_quantity=written_off,
            carried_in_quantity=carried_in,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def bucket(
        self,
        balance: nc_leave_balance,
        *,
        original,
        source: str = "upfront",
        reserved=ZERO,
        used=ZERO,
        expired=ZERO,
        transferred=ZERO,
        written_off=ZERO,
        credit_date: date | None = None,
        accrual_period: date | None = None,
        expiry_processed_at: datetime | None = None,
        source_bucket_id=None,
        source_credit_date: date | None = None,
        applied_cap=None,
    ) -> nc_leave_balance_bucket:
        row = nc_leave_balance_bucket(
            leave_balance_id=balance.leave_balance_id,
            job_code=balance.job_code,
            leave_type_id=balance.leave_type_id,
            type_code=balance.type_code,
            leave_year=balance.leave_year,
            source=source,
            credit_date=credit_date or date(balance.leave_year, 6, 1),
            accrual_period=accrual_period,
            original_quantity=original,
            reserved_quantity=reserved,
            used_quantity=used,
            expired_quantity=expired,
            transferred_quantity=transferred,
            written_off_quantity=written_off,
            expiry_processed_at=expiry_processed_at,
            source_bucket_id=source_bucket_id,
            source_credit_date=source_credit_date,
            applied_cap_quantity=applied_cap,
            idempotency_key=f"bucket-{uuid.uuid4()}",
        )
        self.session.add(row)
        self.session.flush()
        return row

    def fund(self, **kwargs):
        original = kwargs.pop("original", d("2.0000"))
        count_original = kwargs.pop("count_original", True)
        credited = kwargs.pop("credited", original if count_original else ZERO)
        components = {
            name: kwargs.pop(name, ZERO)
            for name in (
                "reserved",
                "used",
                "expired",
                "transferred",
                "written_off",
                "carried_in",
            )
        }
        balance = self.balance(
            year=kwargs.pop("year", 2026),
            credited=credited,
            reserved=components["reserved"],
            used=components["used"],
            expired=components["expired"],
            transferred=components["transferred"],
            written_off=components["written_off"],
            carried_in=components["carried_in"],
        )
        bucket = self.bucket(
            balance,
            original=original,
            reserved=components["reserved"],
            used=components["used"],
            expired=components["expired"],
            transferred=components["transferred"],
            written_off=components["written_off"],
            **kwargs,
        )
        return balance, bucket

    def request_day(self, *, when: date = date(2026, 11, 20), session_name="first_half"):
        request = nc_leave_request(
            job_code=self.employee.job_code,
            leave_policy_id=self.policy.leave_policy_id,
            leave_type_id=self.leave_type.leave_type_id,
            type_code="EL",
            leave_year=when.year,
            status="pending",
            is_retroactive=False,
            retroactive_window_days=7,
            is_hr_exception=False,
            routed_to="hr",
            submitted_by_user_id=self.user.user_id,
            start_date=when,
            end_date=when,
            total_quantity=d("0.5000"),
            reservation_cycle=1,
        )
        self.session.add(request)
        self.session.flush()
        day = nc_leave_request_day(
            leave_request_code=request.leave_request_code,
            job_code=self.employee.job_code,
            leave_date=when,
            session=session_name,
            quantity=d("0.5000"),
            blocks_calendar=True,
        )
        self.session.add(day)
        self.session.flush()
        return request, day

    def allocation(self, bucket, day, quantity=d("0.5000")):
        row = nc_leave_allocation(
            leave_request_day_id=day.leave_request_day_id,
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            reservation_cycle=1,
            quantity=quantity,
        )
        self.session.add(row)
        self.session.flush()
        return row


@pytest.fixture
def books(db):
    return Books(db)


def _post(bucket, **kwargs) -> LedgerPost:
    values = {
        "entry_type": "reservation",
        "idempotency_key": f"key-{uuid.uuid4()}",
        "leave_balance_bucket_id": bucket.leave_balance_bucket_id,
        "actor_kind": "system",
        "reserved_delta": d("0.5000"),
    }
    values.update(kwargs)
    return LedgerPost(**values)


def _refresh(db, balance, bucket):
    db.refresh(balance)
    db.refresh(bucket)


@pytest.mark.parametrize(
    ("entry_type", "source", "credit"),
    [
        ("upfront_credit", "upfront", "7.0000"),
        ("monthly_accrual", "monthly_accrual", "1.3333"),
    ],
)
def test_credit_entries_increase_snapshot_credited_only(
    db, books, entry_type, source, credit
):
    amount = d(credit)
    balance, bucket = books.fund(
        original=amount,
        source=source,
        count_original=False,
        accrual_period=date(2026, 6, 1) if source == "monthly_accrual" else None,
    )
    row = post_transaction(
        db,
        LedgerPost(
            entry_type=entry_type,
            idempotency_key=f"{entry_type}-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=amount,
        ),
    )
    _refresh(db, balance, bucket)
    assert row.entry_type == entry_type
    assert row.credited_delta == amount
    assert row.job_code == bucket.job_code
    assert row.leave_type_id == bucket.leave_type_id
    assert row.type_code == "EL"
    assert row.leave_year == 2026
    assert balance.credited_quantity == amount
    assert balance.carried_in_quantity == ZERO
    assert bucket.original_quantity == amount
    assert bucket.reserved_quantity == ZERO


def test_carry_forward_in_also_increases_carried_in(db, books):
    prior, source = books.fund(
        year=2025,
        original=d("2.0000"),
        credit_date=date(2025, 3, 31),
    )
    balance = books.balance(year=2026)
    bucket = books.bucket(
        balance,
        original=d("2.0000"),
        source="carry_forward",
        credit_date=date(2026, 1, 1),
        source_bucket_id=source.leave_balance_bucket_id,
        source_credit_date=source.credit_date,
        applied_cap=d("30.0000"),
    )
    post_transaction(
        db,
        LedgerPost(
            entry_type="carry_forward_in",
            idempotency_key=f"carry-in-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=d("2.0000"),
        ),
    )
    _refresh(db, balance, bucket)
    assert balance.credited_quantity == d("2.0000")
    assert balance.carried_in_quantity == d("2.0000")
    assert bucket.original_quantity == d("2.0000")
    assert prior.credited_quantity == d("2.0000")


def test_carry_forward_out_transfers_without_changing_original(db, books):
    balance, bucket = books.fund()
    post_transaction(
        db,
        LedgerPost(
            entry_type="carry_forward_out",
            idempotency_key=f"carry-out-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            transferred_delta=d("0.5000"),
        ),
    )
    _refresh(db, balance, bucket)
    assert bucket.transferred_quantity == d("0.5000")
    assert balance.transferred_quantity == d("0.5000")
    assert bucket.original_quantity == d("2.0000")
    assert balance.credited_quantity == d("2.0000")


def test_reservation_increases_reserved_on_bucket_and_snapshot(db, books):
    balance, bucket = books.fund()
    _request, day, allocation = _allocation(books, bucket)
    row = post_transaction(
        db,
        _post(
            bucket,
            leave_allocation_id=allocation.leave_allocation_id,
            leave_request_code=_request.leave_request_code,
            leave_request_day_id=day.leave_request_day_id,
        ),
    )
    _refresh(db, balance, bucket)
    assert row.leave_allocation_id == allocation.leave_allocation_id
    assert bucket.reserved_quantity == d("0.5000")
    assert balance.reserved_quantity == d("0.5000")
    assert bucket.used_quantity == ZERO


def _allocation(books, bucket):
    request, day = books.request_day()
    return request, day, books.allocation(bucket, day)


@pytest.mark.parametrize(
    ("processed", "expired"),
    [(False, "0.0000"), (True, "0.5000")],
)
def test_reservation_release_pairs_expired_delta_with_bucket_state(
    db, books, processed, expired
):
    stamp = datetime(2026, 12, 31, tzinfo=timezone.utc) if processed else None
    balance, bucket = books.fund(reserved=d("0.5000"), expiry_processed_at=stamp)
    _request, day, allocation = _allocation(books, bucket)
    post_transaction(
        db,
        _post(
            bucket,
            entry_type="reservation_release",
            reserved_delta=d("-0.5000"),
            expired_delta=d(expired),
            leave_allocation_id=allocation.leave_allocation_id,
            leave_request_code=_request.leave_request_code,
            leave_request_day_id=day.leave_request_day_id,
        ),
    )
    _refresh(db, balance, bucket)
    assert bucket.reserved_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert bucket.expired_quantity == d(expired)
    assert balance.expired_quantity == d(expired)


def test_usage_converts_reserved_to_used_even_after_expiry(db, books):
    balance, bucket = books.fund(
        reserved=d("0.5000"),
        expiry_processed_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )
    _request, _day, allocation = _allocation(books, bucket)
    post_transaction(
        db,
        _post(
            bucket,
            entry_type="usage",
            reserved_delta=d("-0.5000"),
            used_delta=d("0.5000"),
            leave_allocation_id=allocation.leave_allocation_id,
        ),
    )
    _refresh(db, balance, bucket)
    assert bucket.reserved_quantity == ZERO
    assert bucket.used_quantity == d("0.5000")
    assert bucket.expired_quantity == ZERO
    assert balance.used_quantity == d("0.5000")
    assert balance.expired_quantity == ZERO


@pytest.mark.parametrize(
    ("processed", "expired"),
    [(False, "0.0000"), (True, "0.5000")],
)
def test_restoration_pairs_expired_delta_with_bucket_state(
    db, books, processed, expired
):
    stamp = datetime(2026, 12, 31, tzinfo=timezone.utc) if processed else None
    balance, bucket = books.fund(used=d("0.5000"), expiry_processed_at=stamp)
    _request, _day, allocation = _allocation(books, bucket)
    post_transaction(
        db,
        _post(
            bucket,
            entry_type="restoration",
            reserved_delta=ZERO,
            used_delta=d("-0.5000"),
            expired_delta=d(expired),
            leave_allocation_id=allocation.leave_allocation_id,
        ),
    )
    _refresh(db, balance, bucket)
    assert bucket.used_quantity == ZERO
    assert bucket.expired_quantity == d(expired)
    assert balance.used_quantity == ZERO
    assert balance.expired_quantity == d(expired)


def test_expiry_reduces_available_and_does_not_touch_reserved(db, books):
    balance, bucket = books.fund()
    post_transaction(
        db,
        LedgerPost(
            entry_type="expiry",
            idempotency_key=f"expire-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            expired_delta=d("0.5000"),
        ),
    )
    _refresh(db, balance, bucket)
    assert bucket.expired_quantity == d("0.5000")
    assert balance.expired_quantity == d("0.5000")
    assert bucket.reserved_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")


def test_positive_hr_adjustment_credits_an_adjustment_bucket(db, books):
    balance, bucket = books.fund(
        original=d("1.0000"),
        source="hr_adjustment",
        count_original=False,
    )
    row = post_transaction(
        db,
        LedgerPost(
            entry_type="hr_adjustment",
            idempotency_key=f"hr-adjustment-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="hr",
            actor_user_id=books.hr_user.user_id,
            credited_delta=d("1.0000"),
            reason="Opening correction",
        ),
    )
    _refresh(db, balance, bucket)
    assert row.actor_kind == "hr"
    assert row.reason == "Opening correction"
    assert balance.credited_quantity == d("1.0000")
    assert bucket.original_quantity == d("1.0000")
    assert bucket.written_off_quantity == ZERO


def test_negative_hr_adjustment_writes_off_available_quantity(db, books):
    balance, bucket = books.fund()
    post_transaction(
        db,
        LedgerPost(
            entry_type="hr_adjustment",
            idempotency_key=f"hr-adjustment-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="hr",
            actor_user_id=books.hr_user.user_id,
            written_off_delta=d("0.5000"),
            reason="Unavailable balance",
        ),
    )
    _refresh(db, balance, bucket)
    assert bucket.written_off_quantity == d("0.5000")
    assert balance.written_off_quantity == d("0.5000")
    assert bucket.original_quantity == d("2.0000")
    assert balance.credited_quantity == d("2.0000")
    assert bucket.reserved_quantity == ZERO
    assert bucket.used_quantity == ZERO


def test_reversal_appends_the_opposite_and_leaves_the_original(db, books):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    original = post_transaction(
        db,
        _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
    )
    original_id = original.leave_transaction_id
    original_reserved = original.reserved_delta
    reversal = reverse_transaction(
        db,
        transaction_id=original.leave_transaction_id,
        idempotency_key=f"reversal-{uuid.uuid4()}",
        actor_kind="hr",
        actor_user_id=books.hr_user.user_id,
        reason="Posted against the wrong request",
    )
    db.refresh(original)
    _refresh(db, balance, bucket)
    assert _count(db) == 2
    assert original.leave_transaction_id == original_id
    assert original.entry_type == "reservation"
    assert original.reserved_delta == original_reserved
    assert reversal.entry_type == "reversal"
    assert reversal.reverses_transaction_id == original_id
    assert reversal.reserved_delta == d("-0.5000")
    assert reversal.leave_allocation_id == allocation.leave_allocation_id
    assert bucket.reserved_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert "updated_at" not in nc_leave_transaction.__table__.columns


def test_reversal_of_carry_forward_restores_carried_in(db, books):
    _prior, source = books.fund(year=2025, credit_date=date(2025, 3, 31))
    balance = books.balance(year=2026)
    bucket = books.bucket(
        balance,
        original=d("2.0000"),
        source="carry_forward",
        credit_date=date(2026, 1, 1),
        source_bucket_id=source.leave_balance_bucket_id,
        source_credit_date=source.credit_date,
        applied_cap=d("30.0000"),
    )
    credited = post_transaction(
        db,
        LedgerPost(
            entry_type="carry_forward_in",
            idempotency_key=f"carry-in-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=d("2.0000"),
        ),
    )
    reverse_transaction(
        db,
        transaction_id=credited.leave_transaction_id,
        idempotency_key=f"reverse-carry-{uuid.uuid4()}",
        actor_kind="system",
    )
    _refresh(db, balance, bucket)
    assert balance.credited_quantity == ZERO
    assert balance.carried_in_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")


@pytest.mark.parametrize(
    ("actor_kind", "use_actor", "allowed"),
    [
        ("system", False, True),
        ("system", True, False),
        ("employee", True, True),
        ("employee", False, False),
        ("manager", True, True),
        ("hr", True, True),
        ("admin", False, False),
    ],
)
def test_actor_kind_and_actor_user_combinations(db, books, actor_kind, use_actor, allowed):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    post = _post(
        bucket,
        actor_kind=actor_kind,
        actor_user_id=books.user.user_id if use_actor else None,
        leave_allocation_id=allocation.leave_allocation_id,
    )
    if allowed:
        row = post_transaction(db, post)
        assert row.actor_kind == actor_kind
        assert row.actor_user_id == post.actor_user_id
    else:
        with pytest.raises(LedgerError) as caught:
            post_transaction(db, post)
        assert type(caught.value) is LedgerError
        assert balance.reserved_quantity == ZERO


def test_hr_adjustment_rejects_a_non_hr_actor(db, books):
    _balance, bucket = books.fund()
    with pytest.raises(LedgerError, match="actor_kind hr"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="hr_adjustment",
                idempotency_key="hr-adjustment-employee",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="employee",
                actor_user_id=books.user.user_id,
                written_off_delta=d("0.5000"),
                reason="Not HR",
            ),
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {
            "leave_balance_bucket_id": uuid.uuid4(),
            "leave_allocation_id": uuid.uuid4(),
        },
        {
            "entry_type": "usage",
            "reserved_delta": d("-0.5000"),
            "used_delta": d("0.5000"),
        },
        {"entry_type": "reservation_release", "reserved_delta": d("-0.5000")},
        {
            "entry_type": "restoration",
            "reserved_delta": ZERO,
            "used_delta": d("-0.5000"),
        },
        {"entry_type": "reversal", "reserved_delta": d("-0.5000")},
        {
            "entry_type": "hr_adjustment",
            "actor_kind": "hr",
            "actor_user_id": None,
            "written_off_delta": d("0.5000"),
            "reserved_delta": ZERO,
        },
        {
            "entry_type": "reversal",
            "actor_kind": "hr",
            "actor_user_id": "hr",
            "reserved_delta": d("-0.5000"),
        },
    ],
)
def test_missing_required_references_are_refused(db, books, kwargs):
    _balance, bucket = books.fund(reserved=d("0.5000"), used=d("0.5000"))
    payload = _post(bucket)
    values = {
        "entry_type": payload.entry_type,
        "idempotency_key": f"missing-{uuid.uuid4()}",
        "leave_balance_bucket_id": payload.leave_balance_bucket_id,
        "actor_kind": payload.actor_kind,
        "reserved_delta": payload.reserved_delta,
    }
    values.update(kwargs)
    if values.get("actor_user_id") == "hr":
        values["actor_user_id"] = books.hr_user.user_id
    with pytest.raises(LedgerError) as caught:
        post_transaction(db, LedgerPost(**values))
    assert type(caught.value) is LedgerError
    assert _count(db) == 0


def test_unknown_optional_references_are_refused(db, books):
    _balance, bucket = books.fund()
    _request, day, allocation = _allocation(books, bucket)
    missing = uuid.uuid4()
    with pytest.raises(LedgerError, match="leave request action"):
        post_transaction(
            db,
            _post(
                bucket,
                leave_allocation_id=allocation.leave_allocation_id,
                leave_request_action_id=missing,
            ),
        )
    with pytest.raises(LedgerError, match="leave allocation"):
        post_transaction(
            db,
            _post(bucket, entry_type="usage", reserved_delta=d("-0.5000"), used_delta=d("0.5000"), leave_allocation_id=missing),
        )
    _other_request, other_day = books.request_day(session_name="second_half")
    with pytest.raises(LedgerError, match="does not match the allocation"):
        post_transaction(
            db,
            _post(
                bucket,
                leave_allocation_id=allocation.leave_allocation_id,
                leave_request_day_id=other_day.leave_request_day_id,
            ),
        )


def test_allocation_and_bucket_owner_must_match(db, books):
    balance, bucket = books.fund(original=d("4.0000"))
    other = books.bucket(balance, original=d("2.0000"))
    _request, day, allocation = _allocation(books, other)
    with pytest.raises(LedgerError, match="different bucket"):
        post_transaction(
            db,
            _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
        )
    savepoint = db.begin_nested()
    bucket.job_code = books.other_employee.job_code
    db.flush()
    with pytest.raises(LedgerError, match="does not match its balance"):
        post_transaction(
            db,
            _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
        )
    savepoint.rollback()
    db.expire_all()
    assert db.get(nc_leave_balance, balance.leave_balance_id).job_code == books.employee.job_code


@pytest.mark.parametrize(
    "overrides",
    [
        {"reserved_delta": ZERO},
        {"reserved_delta": d("-0.5000")},
        {"reserved_delta": d("0.5000"), "credited_delta": d("0.5000")},
        {"reserved_delta": Decimal("0.00001")},
        {"reserved_delta": Decimal("10000")},
        {"reserved_delta": Decimal("NaN")},
        {"reserved_delta": Decimal("Infinity")},
        {"reserved_delta": 1},
        {"reserved_delta": 0.5},
        {"reserved_delta": True},
        {"idempotency_key": ""},
        {"idempotency_key": "x" * 151},
        {
            "entry_type": "usage",
            "reserved_delta": d("-0.5000"),
            "used_delta": d("0.4000"),
        },
        {
            "entry_type": "expiry",
            "reserved_delta": ZERO,
            "expired_delta": d("0.5000"),
            "transferred_delta": d("0.5000"),
        },
        {
            "entry_type": "reservation_release",
            "reserved_delta": d("-0.5000"),
            "expired_delta": d("0.2500"),
        },
    ],
)
def test_zero_and_invalid_deltas_are_refused(db, books, overrides):
    _balance, bucket = books.fund(reserved=d("0.5000"))
    _request, _day, allocation = _allocation(books, bucket)
    values = {
        "entry_type": "reservation",
        "idempotency_key": f"bad-{uuid.uuid4()}",
        "leave_balance_bucket_id": bucket.leave_balance_bucket_id,
        "actor_kind": "system",
        "reserved_delta": d("0.5000"),
        "leave_allocation_id": allocation.leave_allocation_id,
    }
    values.update(overrides)
    with pytest.raises(LedgerError) as caught:
        post_transaction(db, LedgerPost(**values))
    assert type(caught.value) is LedgerError
    assert bucket.reserved_quantity == d("0.5000")


def test_movements_beyond_available_quantity_are_refused(db, books):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    with pytest.raises(LedgerError, match="exceed"):
        post_transaction(
            db,
            _post(bucket, reserved_delta=d("2.5000"), leave_allocation_id=allocation.leave_allocation_id),
        )
    with pytest.raises(LedgerError, match="exceed"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="expiry",
                idempotency_key=f"expire-{uuid.uuid4()}",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                expired_delta=d("2.5000"),
            ),
        )
    with pytest.raises(LedgerError, match="exceed"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="hr_adjustment",
                idempotency_key=f"hr-adjustment-{uuid.uuid4()}",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="hr",
                actor_user_id=books.hr_user.user_id,
                written_off_delta=d("2.5000"),
                reason="Too large",
            ),
        )
    _refresh(db, balance, bucket)
    assert balance.credited_quantity == d("2.0000")
    assert bucket.reserved_quantity == ZERO
    assert _count(db) == 0


def test_exact_repeat_returns_the_same_row_without_a_second_movement(db, books):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    post = _post(bucket, idempotency_key="reserve-once", leave_allocation_id=allocation.leave_allocation_id)
    first = post_transaction(db, post)
    second = post_transaction(db, post)
    _refresh(db, balance, bucket)
    assert second.leave_transaction_id == first.leave_transaction_id
    assert _count(db) == 1
    assert bucket.reserved_quantity == d("0.5000")
    assert balance.reserved_quantity == d("0.5000")


def test_reused_key_with_a_different_movement_conflicts(db, books):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    post_transaction(
        db,
        _post(
            bucket,
            idempotency_key="reserve-once",
            leave_allocation_id=allocation.leave_allocation_id,
        ),
    )
    with pytest.raises(LedgerConflict):
        post_transaction(
            db,
            _post(
                bucket,
                idempotency_key="reserve-once",
                actor_kind="employee",
                actor_user_id=books.user.user_id,
                leave_allocation_id=allocation.leave_allocation_id,
            ),
        )
    _refresh(db, balance, bucket)
    assert _count(db) == 1
    assert bucket.reserved_quantity == d("0.5000")


def test_unique_violation_after_a_lost_lookup_does_not_double_post(db, books, monkeypatch):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    post = _post(
        bucket,
        idempotency_key="reserve-race",
        leave_allocation_id=allocation.leave_allocation_id,
    )
    post_transaction(db, post)
    calls = {"count": 0}
    real_existing = ledger._existing

    def hide_existing(session, key):
        calls["count"] += 1
        if calls["count"] <= 2:
            return None
        return real_existing(session, key)

    monkeypatch.setattr(ledger, "_existing", hide_existing)
    pending = nc_user(user_code=next(_CODES), accessLevel=1, status=1, deleted=False)
    db.add(pending)
    again = post_transaction(db, post)
    _refresh(db, balance, bucket)
    assert again.idempotency_key == "reserve-race"
    assert _count(db) == 1
    assert bucket.reserved_quantity == d("0.5000")
    assert balance.reserved_quantity == d("0.5000")
    assert db.get(nc_user, pending.user_id) is pending


def test_lost_lookup_still_returns_a_movement_that_no_longer_fits(db, books, monkeypatch):
    balance, bucket = books.fund()
    post = LedgerPost(
        entry_type="expiry",
        idempotency_key="expire-once",
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        actor_kind="system",
        expired_delta=d("2.0000"),
    )
    first = post_transaction(db, post)
    calls = {"count": 0}
    real_existing = ledger._existing

    def hide_first(session, key):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return real_existing(session, key)

    monkeypatch.setattr(ledger, "_existing", hide_first)
    again = post_transaction(db, post)
    _refresh(db, balance, bucket)
    assert again.leave_transaction_id == first.leave_transaction_id
    assert bucket.expired_quantity == d("2.0000")
    assert balance.expired_quantity == d("2.0000")
    assert _count(db) == 1


def test_caller_rollback_removes_the_ledger_row_and_the_quantities(db, books):
    balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    savepoint = db.begin_nested()
    post_transaction(
        db,
        _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
    )
    assert _count(db) == 1
    assert bucket.reserved_quantity == d("0.5000")
    savepoint.rollback()
    db.expire_all()
    assert _count(db) == 0
    restored = db.get(nc_leave_balance_bucket, bucket.leave_balance_bucket_id)
    restored_balance = db.get(nc_leave_balance, balance.leave_balance_id)
    assert restored.reserved_quantity == ZERO
    assert restored_balance.reserved_quantity == ZERO
    posted = post_transaction(
        db,
        _post(
            restored,
            leave_allocation_id=allocation.leave_allocation_id,
        ),
    )
    assert posted.entry_type == "reservation"


def test_post_does_not_commit_or_roll_back_the_caller(db, books, monkeypatch):
    _balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)

    def closed(*_args, **_kwargs):
        raise AssertionError("the ledger closed the caller transaction")

    monkeypatch.setattr(db, "commit", closed)
    monkeypatch.setattr(db, "rollback", closed)
    post_transaction(
        db,
        _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
    )
    assert db.in_transaction()


def test_a_non_idempotency_integrity_error_is_not_treated_as_success(db, books, monkeypatch):
    _balance, bucket = books.fund()
    _request, _day, allocation = _allocation(books, bucket)
    monkeypatch.setattr(ledger, "_validate_shape", lambda _post: None)
    post = LedgerPost(
        entry_type="reservation",
        idempotency_key=f"bad-actor-{uuid.uuid4()}",
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        actor_kind="system",
        actor_user_id=books.user.user_id,
        reserved_delta=d("0.5000"),
        leave_allocation_id=allocation.leave_allocation_id,
    )
    with pytest.raises(IntegrityError):
        post_transaction(db, post)
    assert _count(db) == 0
    assert bucket.reserved_quantity == ZERO
    recovery = post_transaction(
        db,
        _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
    )
    assert recovery.actor_user_id is None


def test_database_rejects_a_ledger_row_for_an_unknown_employee(db, books):
    _balance, bucket = books.fund()
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(
                nc_leave_transaction(
                    job_code=uuid.uuid4(),
                    leave_type_id=bucket.leave_type_id,
                    type_code="EL",
                    leave_year=2026,
                    leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                    actor_kind="system",
                    entry_type="upfront_credit",
                    credited_delta=d("2.0000"),
                    idempotency_key=f"fk-{uuid.uuid4()}",
                )
            )
            db.flush()
    assert _count(db) == 0


def test_release_and_restoration_reject_the_wrong_expiry_pairing(db, books):
    _balance, open_bucket = books.fund(reserved=d("0.5000"), used=d("0.5000"))
    _request, _day, allocation = _allocation(books, open_bucket)
    with pytest.raises(LedgerError, match="expiry state"):
        post_transaction(
            db,
            _post(
                open_bucket,
                entry_type="reservation_release",
                reserved_delta=d("-0.5000"),
                expired_delta=d("0.5000"),
                leave_allocation_id=allocation.leave_allocation_id,
            ),
        )
    closed_balance, closed = books.fund(
        year=2027,
        reserved=d("0.5000"),
        expiry_processed_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )
    _closed_request, closed_day = books.request_day(when=date(2027, 6, 2))
    closed_allocation = books.allocation(closed, closed_day)
    with pytest.raises(LedgerError, match="expiry state"):
        post_transaction(
            db,
            _post(
                closed,
                entry_type="reservation_release",
                reserved_delta=d("-0.5000"),
                expired_delta=ZERO,
                leave_allocation_id=closed_allocation.leave_allocation_id,
            ),
        )
    assert open_bucket.reserved_quantity == d("0.5000")
    assert closed_balance.reserved_quantity == d("0.5000")


def test_credit_must_match_bucket_source_and_original_quantity(db, books):
    _balance, bucket = books.fund(original=d("2.0000"), count_original=False)
    with pytest.raises(LedgerError, match="original quantity"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="upfront_credit",
                idempotency_key=f"partial-{uuid.uuid4()}",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                credited_delta=d("1.0000"),
            ),
        )
    with pytest.raises(LedgerError, match="bucket source"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="monthly_accrual",
                idempotency_key=f"wrong-source-{uuid.uuid4()}",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                credited_delta=d("2.0000"),
            ),
        )


def test_reversal_deltas_and_bucket_must_match_the_original(db, books):
    _balance, bucket = books.fund(original=d("4.0000"))
    other = books.bucket(_balance, original=d("2.0000"))
    _request, _day, allocation = _allocation(books, bucket)
    original = post_transaction(
        db,
        _post(bucket, leave_allocation_id=allocation.leave_allocation_id),
    )
    with pytest.raises(LedgerError, match="opposite"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="reversal",
                idempotency_key=f"bad-reverse-{uuid.uuid4()}",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                reserved_delta=d("-0.1000"),
                leave_allocation_id=allocation.leave_allocation_id,
                reverses_transaction_id=original.leave_transaction_id,
            ),
        )
    with pytest.raises(LedgerError, match="bucket"):
        post_transaction(
            db,
            LedgerPost(
                entry_type="reversal",
                idempotency_key=f"other-bucket-{uuid.uuid4()}",
                leave_balance_bucket_id=other.leave_balance_bucket_id,
                actor_kind="system",
                reserved_delta=d("-0.5000"),
                leave_allocation_id=allocation.leave_allocation_id,
                reverses_transaction_id=original.leave_transaction_id,
            ),
        )
    assert other.reserved_quantity == ZERO
    with pytest.raises(LedgerError, match="reason"):
        reverse_transaction(
            db,
            transaction_id=original.leave_transaction_id,
            idempotency_key=f"hr-reverse-{uuid.uuid4()}",
            actor_kind="hr",
            actor_user_id=books.hr_user.user_id,
        )


def test_cancellation_day_must_belong_to_the_named_cancellation(db, books):
    _balance, bucket = books.fund(used=d("0.5000"))
    request, day, allocation = _allocation(books, bucket)
    cancellation = nc_leave_cancellation(
        leave_request_code=request.leave_request_code,
        requested_by_user_id=books.user.user_id,
        actor_kind="employee",
        reason="Plans changed",
        is_after_start=False,
    )
    db.add(cancellation)
    db.flush()
    _other_request, other_day = books.request_day(when=date(2026, 11, 21))
    cancellation_day = nc_leave_cancellation_day(
        leave_cancellation_id=cancellation.leave_cancellation_id,
        leave_request_day_id=other_day.leave_request_day_id,
        quantity=d("0.5000"),
    )
    db.add(cancellation_day)
    db.flush()
    with pytest.raises(LedgerError, match="different request day"):
        post_transaction(
            db,
            _post(
                bucket,
                entry_type="restoration",
                reserved_delta=ZERO,
                used_delta=d("-0.5000"),
                leave_allocation_id=allocation.leave_allocation_id,
                leave_request_code=request.leave_request_code,
                leave_request_day_id=day.leave_request_day_id,
                leave_cancellation_id=cancellation.leave_cancellation_id,
                leave_cancellation_day_id=cancellation_day.leave_cancellation_day_id,
            ),
        )


def _credit(db, bucket, key: str):
    return post_transaction(
        db,
        LedgerPost(
            entry_type="upfront_credit",
            idempotency_key=key,
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=bucket.original_quantity,
        ),
    )


def _audit_chain(db, books, bucket, *, when: date = date(2026, 11, 20)):
    request, day = books.request_day(when=when)
    allocation = books.allocation(bucket, day)
    action = nc_leave_request_action(
        leave_request_code=request.leave_request_code,
        action_type="submit",
        actor_user_id=books.user.user_id,
        actor_kind="employee",
    )
    cancellation = nc_leave_cancellation(
        leave_request_code=request.leave_request_code,
        requested_by_user_id=books.user.user_id,
        actor_kind="employee",
        reason="Plans changed",
        is_after_start=False,
    )
    db.add_all((action, cancellation))
    db.flush()
    cancellation_day = nc_leave_cancellation_day(
        leave_cancellation_id=cancellation.leave_cancellation_id,
        leave_request_day_id=day.leave_request_day_id,
        quantity=d("0.5000"),
    )
    db.add(cancellation_day)
    db.flush()
    return request, day, allocation, action, cancellation, cancellation_day


def test_complete_reference_chain_is_accepted(db, books):
    _balance, bucket = books.fund(used=d("0.5000"))
    request, day, allocation, action, cancellation, cancellation_day = _audit_chain(
        db, books, bucket
    )
    row = post_transaction(
        db,
        _post(
            bucket,
            entry_type="restoration",
            actor_kind="employee",
            actor_user_id=books.user.user_id,
            reserved_delta=ZERO,
            used_delta=d("-0.5000"),
            leave_allocation_id=allocation.leave_allocation_id,
            leave_request_action_id=action.leave_request_action_id,
            leave_request_code=request.leave_request_code,
            leave_request_day_id=day.leave_request_day_id,
            leave_cancellation_id=cancellation.leave_cancellation_id,
            leave_cancellation_day_id=cancellation_day.leave_cancellation_day_id,
        ),
    )
    assert row.leave_allocation_id == allocation.leave_allocation_id
    assert row.leave_request_code == request.leave_request_code
    assert row.leave_request_day_id == day.leave_request_day_id
    assert row.leave_request_action_id == action.leave_request_action_id
    assert row.leave_cancellation_id == cancellation.leave_cancellation_id
    assert row.leave_cancellation_day_id == cancellation_day.leave_cancellation_day_id
    assert bucket.used_quantity == ZERO


def test_child_references_require_their_parents(db, books):
    _balance, bucket = books.fund(used=d("0.5000"))
    request, day, allocation, action, cancellation, cancellation_day = _audit_chain(
        db, books, bucket
    )
    movement = {
        "entry_type": "restoration",
        "reserved_delta": ZERO,
        "used_delta": d("-0.5000"),
        "leave_allocation_id": allocation.leave_allocation_id,
    }
    cases = (
        (
            "leave request",
            {"leave_request_day_id": day.leave_request_day_id},
        ),
        (
            "leave request",
            {"leave_request_action_id": action.leave_request_action_id},
        ),
        (
            "leave request",
            {"leave_cancellation_id": cancellation.leave_cancellation_id},
        ),
        (
            "its cancellation",
            {
                "leave_request_code": request.leave_request_code,
                "leave_request_day_id": day.leave_request_day_id,
                "leave_cancellation_day_id": cancellation_day.leave_cancellation_day_id,
            },
        ),
        (
            "its request day",
            {
                "leave_request_code": request.leave_request_code,
                "leave_cancellation_id": cancellation.leave_cancellation_id,
                "leave_cancellation_day_id": cancellation_day.leave_cancellation_day_id,
            },
        ),
    )
    for message, extra in cases:
        with pytest.raises(LedgerError, match=message):
            post_transaction(db, _post(bucket, idempotency_key=f"parent-{uuid.uuid4()}", **movement, **extra))
    assert bucket.used_quantity == d("0.5000")
    assert _count(db) == 0


def test_crossed_request_and_cancellation_references_are_refused(db, books):
    _balance, bucket = books.fund(used=d("0.5000"))
    request, day, allocation, _action, cancellation, cancellation_day = _audit_chain(
        db, books, bucket
    )
    other_request, other_day, other_allocation, _other_action, other_cancellation, _other_day_row = (
        _audit_chain(db, books, bucket, when=date(2026, 11, 21))
    )
    second_cancellation = nc_leave_cancellation(
        leave_request_code=request.leave_request_code,
        requested_by_user_id=books.user.user_id,
        actor_kind="employee",
        reason="Second cancellation",
        is_after_start=False,
    )
    db.add(second_cancellation)
    db.flush()
    restoration = {
        "entry_type": "restoration",
        "reserved_delta": ZERO,
        "used_delta": d("-0.5000"),
        "leave_allocation_id": allocation.leave_allocation_id,
        "leave_request_code": request.leave_request_code,
        "leave_request_day_id": day.leave_request_day_id,
    }
    with pytest.raises(LedgerError, match="different request"):
        post_transaction(
            db,
            _post(
                bucket,
                leave_allocation_id=allocation.leave_allocation_id,
                leave_request_code=other_request.leave_request_code,
            ),
        )
    with pytest.raises(LedgerError, match="different request"):
        post_transaction(
            db,
            _post(
                bucket,
                **restoration,
                leave_cancellation_id=other_cancellation.leave_cancellation_id,
                leave_cancellation_day_id=cancellation_day.leave_cancellation_day_id,
            ),
        )
    with pytest.raises(LedgerError, match="different cancellation"):
        post_transaction(
            db,
            _post(
                bucket,
                **restoration,
                leave_cancellation_id=second_cancellation.leave_cancellation_id,
                leave_cancellation_day_id=cancellation_day.leave_cancellation_day_id,
            ),
        )
    with pytest.raises(LedgerError, match="different request"):
        post_transaction(
            db,
            _post(
                bucket,
                entry_type="restoration",
                reserved_delta=ZERO,
                used_delta=d("-0.5000"),
                leave_allocation_id=other_allocation.leave_allocation_id,
                leave_request_code=other_request.leave_request_code,
                leave_request_day_id=other_day.leave_request_day_id,
                leave_cancellation_id=cancellation.leave_cancellation_id,
                leave_cancellation_day_id=cancellation_day.leave_cancellation_day_id,
            ),
        )
    with pytest.raises(LedgerError, match="does not match the allocation"):
        post_transaction(
            db,
            _post(
                bucket,
                entry_type="restoration",
                reserved_delta=ZERO,
                used_delta=d("-0.5000"),
                leave_allocation_id=allocation.leave_allocation_id,
                leave_request_code=request.leave_request_code,
                leave_request_day_id=other_day.leave_request_day_id,
            ),
        )
    assert other_day.leave_request_code == other_request.leave_request_code
    assert cancellation.leave_request_code == request.leave_request_code
    assert bucket.used_quantity == d("0.5000")
    assert _count(db) == 0


def test_available_credit_can_be_reversed_without_changing_the_original(db, books):
    balance, bucket = books.fund(original=d("2.0000"), count_original=False)
    credit = _credit(db, bucket, "upfront-open")
    credit_id = credit.leave_transaction_id
    credit_delta = credit.credited_delta
    reversal = reverse_transaction(
        db,
        transaction_id=credit.leave_transaction_id,
        idempotency_key="reverse-open-credit",
        actor_kind="system",
    )
    db.refresh(credit)
    _refresh(db, balance, bucket)
    assert credit.leave_transaction_id == credit_id
    assert credit.entry_type == "upfront_credit"
    assert credit.credited_delta == credit_delta
    assert credit.reverses_transaction_id is None
    assert reversal.entry_type == "reversal"
    assert reversal.reverses_transaction_id == credit_id
    assert reversal.credited_delta == d("-2.0000")
    assert balance.credited_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")
    assert bucket.reserved_quantity == ZERO
    assert _count(db) == 2


@pytest.mark.parametrize(
    "quantity_name",
    [
        "reserved_quantity",
        "used_quantity",
        "expired_quantity",
        "transferred_quantity",
        "written_off_quantity",
    ],
)
def test_credit_reversal_is_refused_when_any_portion_is_consumed(
    db, books, quantity_name
):
    balance, bucket = books.fund(original=d("2.0000"), count_original=False)
    other = books.bucket(balance, original=d("2.0000"))
    credit = _credit(db, bucket, f"upfront-{quantity_name}")
    _credit(db, other, f"upfront-cover-{quantity_name}")
    credit_delta = credit.credited_delta
    setattr(bucket, quantity_name, d("0.5000"))
    setattr(balance, quantity_name, d("0.5000"))
    db.flush()
    with pytest.raises(LedgerError, match="full credited amount"):
        reverse_transaction(
            db,
            transaction_id=credit.leave_transaction_id,
            idempotency_key=f"reverse-{quantity_name}",
            actor_kind="system",
        )
    db.refresh(credit)
    _refresh(db, balance, bucket)
    assert credit.entry_type == "upfront_credit"
    assert credit.credited_delta == credit_delta
    assert credit.reverses_transaction_id is None
    assert balance.credited_quantity == d("4.0000")
    assert getattr(balance, quantity_name) == d("0.5000")
    assert bucket.original_quantity == d("2.0000")
    assert getattr(bucket, quantity_name) == d("0.5000")
    assert _count(db) == 2


class TestPostgresLedger:
    """PostgreSQL ledger coverage on nucleus_alembic_scratch.

    One session posts, replays, and rolls back. Two transactions are not
    interleaved, and ``SELECT ... FOR UPDATE`` is not asserted.
    """

    def test_connection_is_the_scratch_database(self, postgres_db):
        row = postgres_db.execute(
            text(
                "SELECT current_database(), make_date(2026, 1, 1), "
                "btrim(' x '), trunc(1.9), EXTRACT(YEAR FROM DATE '2026-11-20')"
            )
        ).one()
        assert row[0] == "nucleus_alembic_scratch"
        assert str(row[1]) == "2026-01-01"
        assert str(row[2]).strip() == "x"
        assert int(row[3]) == 1
        assert int(row[4]) == 2026

    def test_credit_reversal_and_idempotent_replay(self, postgres_db):
        books = Books(postgres_db)
        balance, bucket = books.fund(original=d("2.0000"), count_original=False)
        credit = _credit(postgres_db, bucket, "pg-upfront")
        again = post_transaction(
            postgres_db,
            LedgerPost(
                entry_type="upfront_credit",
                idempotency_key="pg-upfront",
                leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                actor_kind="system",
                credited_delta=d("2.0000"),
            ),
        )
        reversal = reverse_transaction(
            postgres_db,
            transaction_id=credit.leave_transaction_id,
            idempotency_key="pg-reverse",
            actor_kind="system",
        )
        postgres_db.refresh(credit)
        postgres_db.refresh(balance)
        assert again.leave_transaction_id == credit.leave_transaction_id
        assert credit.entry_type == "upfront_credit"
        assert credit.credited_delta == d("2.0000")
        assert reversal.credited_delta == d("-2.0000")
        assert balance.credited_quantity == ZERO
        assert postgres_db.get_bind().dialect.name == "postgresql"

    def test_unknown_employee_foreign_key_is_rejected(self, postgres_db):
        books = Books(postgres_db)
        _balance, bucket = books.fund()
        with pytest.raises(IntegrityError):
            with postgres_db.begin_nested():
                postgres_db.add(
                    nc_leave_transaction(
                        job_code=uuid.uuid4(),
                        leave_type_id=bucket.leave_type_id,
                        type_code="EL",
                        leave_year=2026,
                        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
                        actor_kind="system",
                        entry_type="upfront_credit",
                        credited_delta=d("2.0000"),
                        idempotency_key=f"pg-fk-{uuid.uuid4()}",
                    )
                )
                postgres_db.flush()
        assert _count(postgres_db) == 0


_LOCK_WAIT = 8.0
_POLL_WAIT = 3.0


def _require_scratch_engine(engine) -> None:
    if engine.url.database != "nucleus_alembic_scratch":
        pytest.fail(
            "Refusing PostgreSQL concurrency test on "
            f"{engine.url.database!r}.",
            pytrace=False,
        )


def _open_scratch_session(engine):
    """Own connection and session. Caller closes both.

    The session must start the transaction. A statement executed on the
    connection first would leave an outer transaction that ``commit()``
    does not finish.
    """

    _require_scratch_engine(engine)
    connection = engine.connect()
    session = Session(bind=connection)
    try:
        current = session.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(
                "PostgreSQL connection is not nucleus_alembic_scratch. "
                f"Refusing database {current!r}.",
                pytrace=False,
            )
        session.execute(text("SET lock_timeout = '8s'"))
        session.execute(text("SET statement_timeout = '10s'"))
    except Exception:
        session.close()
        connection.close()
        raise
    return session, connection


def _finish(session, connection, *, commit: bool) -> None:
    try:
        if session is not None:
            if commit:
                session.commit()
            else:
                session.rollback()
    finally:
        if session is not None:
            session.close()
        if connection is not None:
            connection.close()


def _seed_balance(engine):
    """Commit one funded bucket so other connections can lock it."""

    session, connection = _open_scratch_session(engine)
    try:
        books = Books(session)
        balance, bucket = books.fund(original=d("2.0000"))
        identity = {
            "job_code": books.employee.job_code,
            "other_job_code": books.other_employee.job_code,
            "user_ids": (books.user.user_id, books.hr_user.user_id),
            "policy_id": books.policy.leave_policy_id,
            "balance_id": balance.leave_balance_id,
            "bucket_id": bucket.leave_balance_bucket_id,
        }
        schema = session.execute(
            text(
                """
                SELECT namespace.nspname
                FROM leave_ledger_it.nc_leave_balance AS balance
                JOIN pg_class AS relation ON relation.oid = balance.tableoid
                JOIN pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE balance.leave_balance_id = :balance_id
                """
            ),
            {"balance_id": identity["balance_id"]},
        ).scalar_one()
        if schema != "leave_ledger_it":
            pytest.fail(
                f"Seed row is in schema {schema!r}, not leave_ledger_it.",
                pytrace=False,
            )
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _clear_ledger_rows(engine) -> None:
    """Delete rows this module committed inside ``leave_ledger_it``."""

    session, connection = _open_scratch_session(engine)
    try:
        for model in (
            nc_leave_transaction,
            nc_leave_allocation,
            nc_leave_cancellation_day,
            nc_leave_cancellation,
            nc_leave_request_action,
            nc_leave_request_day,
            nc_leave_request,
            nc_leave_balance_bucket,
            nc_leave_balance,
            nc_leave_type,
            nc_leave_policy,
            nc_EmployeeDetails,
            nc_user,
        ):
            session.execute(delete(model))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _expiry_post(bucket_id, key: str, amount: str = "0.5000") -> LedgerPost:
    return LedgerPost(
        entry_type="expiry",
        idempotency_key=key,
        leave_balance_bucket_id=bucket_id,
        actor_kind="system",
        expired_delta=d(amount),
    )


def _transfer_post(bucket_id, key: str) -> LedgerPost:
    return LedgerPost(
        entry_type="carry_forward_out",
        idempotency_key=key,
        leave_balance_bucket_id=bucket_id,
        actor_kind="system",
        transferred_delta=d("0.5000"),
    )


def _lock_waiters(connection) -> list[tuple]:
    """Backends blocked on the balance row lock.

    PostgreSQL reports that wait as an ungranted ``transactionid`` ShareLock.
    The blocked statement is still the balance ``SELECT ... FOR UPDATE``, and
    the holder keeps the ``leave_ledger_it.nc_leave_balance`` row locks.
    """

    return list(
        connection.execute(
            text(
                """
                SELECT DISTINCT blocked.pid,
                       blocked.wait_event_type,
                       blocked.wait_event,
                       waiting_lock.locktype,
                       waiting_lock.mode,
                       relation.relname
                FROM pg_stat_activity AS blocked
                JOIN pg_locks AS waiting_lock
                  ON waiting_lock.pid = blocked.pid
                 AND NOT waiting_lock.granted
                 AND waiting_lock.locktype = 'transactionid'
                JOIN pg_locks AS held_lock
                  ON held_lock.locktype = 'transactionid'
                 AND held_lock.transactionid = waiting_lock.transactionid
                 AND held_lock.granted
                 AND held_lock.mode = 'ExclusiveLock'
                 AND held_lock.pid <> blocked.pid
                JOIN pg_locks AS holder_row
                  ON holder_row.pid = held_lock.pid
                 AND holder_row.granted
                JOIN pg_class AS relation ON relation.oid = holder_row.relation
                JOIN pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE blocked.datname = current_database()
                  AND blocked.wait_event_type = 'Lock'
                  AND blocked.wait_event = 'transactionid'
                  AND namespace.nspname = 'leave_ledger_it'
                  AND relation.relname = 'nc_leave_balance'
                  AND blocked.query LIKE '%FOR UPDATE%'
                """
            )
        ).all()
    )


def _await_balance_lock(engine) -> tuple:
    """Poll until another backend is blocked on the balance row lock."""

    _require_scratch_engine(engine)
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(
                "Lock observer is not connected to nucleus_alembic_scratch.",
                pytrace=False,
            )
        deadline = time.monotonic() + _POLL_WAIT
        while time.monotonic() < deadline:
            waiters = _lock_waiters(connection)
            if waiters:
                return waiters[0]
            time.sleep(0.02)
        return None
    finally:
        connection.close()


def _overlap_posts(engine, posts: list[LedgerPost]) -> dict:
    """Run one post per connection and hold the lock winner until the other blocks.

    The two sessions share nothing. The returned evidence is a PostgreSQL
    waiter observed before the winner is allowed to commit.
    """

    if len(posts) != 2:
        raise AssertionError("overlap requires two posts")
    release = threading.Event()
    holding = threading.Event()
    started = threading.Barrier(2)
    boxes: list[dict] = [{}, {}]

    def _worker(index: int, post: LedgerPost) -> None:
        session = None
        connection = None
        try:
            session, connection = _open_scratch_session(engine)
            started.wait(timeout=_LOCK_WAIT)
            row = post_transaction(session, post)
            boxes[index]["transaction_id"] = row.leave_transaction_id
            holding.set()
            if not release.wait(timeout=_LOCK_WAIT):
                raise TimeoutError("the overlapping ledger post was not released")
            session.commit()
            boxes[index]["committed_at"] = time.monotonic()
        except Exception as exc:
            boxes[index]["error"] = exc
            if session is not None:
                session.rollback()
        finally:
            if session is not None:
                session.close()
            if connection is not None:
                connection.close()

    threads = [
        threading.Thread(target=_worker, args=(index, post), name=f"ledger-{index}")
        for index, post in enumerate(posts)
    ]
    try:
        for thread in threads:
            thread.start()
        if not holding.wait(timeout=_LOCK_WAIT):
            errors = [box["error"] for box in boxes if "error" in box]
            if errors:
                raise errors[0]
            raise AssertionError("neither ledger post acquired the balance lock")
        waiter = _await_balance_lock(engine)
        if waiter is None:
            release.set()
            for thread in threads:
                thread.join(timeout=_LOCK_WAIT)
            errors = [box["error"] for box in boxes if "error" in box]
            if errors:
                raise errors[0]
            raise AssertionError(
                "the second transaction did not block on the row lock"
            )
        release_at = time.monotonic()
        release.set()
        for thread in threads:
            thread.join(timeout=_LOCK_WAIT)
        if any(thread.is_alive() for thread in threads):
            raise AssertionError("a ledger transaction did not finish before the timeout")
        for box in boxes:
            if "error" in box:
                raise box["error"]
        return {
            "ids": [box["transaction_id"] for box in boxes],
            "committed_at": [box["committed_at"] for box in boxes],
            "release_at": release_at,
            "waiter": waiter,
        }
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=_LOCK_WAIT)


def _quantities(row, *names: str) -> dict:
    return {name: getattr(row, name) for name in names}


_BALANCE_QUANTITIES = (
    "credited_quantity",
    "reserved_quantity",
    "used_quantity",
    "expired_quantity",
    "transferred_quantity",
    "written_off_quantity",
)
_BUCKET_QUANTITIES = (
    "original_quantity",
    "reserved_quantity",
    "used_quantity",
    "expired_quantity",
    "transferred_quantity",
    "written_off_quantity",
)


def _read_quantities(engine, identity) -> tuple:
    session, connection = _open_scratch_session(engine)
    try:
        balance = session.get(nc_leave_balance, identity["balance_id"])
        bucket = session.get(nc_leave_balance_bucket, identity["bucket_id"])
        count = session.scalar(
            select(func.count())
            .select_from(nc_leave_transaction)
            .where(
                nc_leave_transaction.leave_balance_bucket_id == identity["bucket_id"]
            )
        )
        return (
            _quantities(balance, *_BALANCE_QUANTITIES),
            _quantities(bucket, *_BUCKET_QUANTITIES),
            count,
        )
    finally:
        _finish(session, connection, commit=False)


class TestPostgresLedgerConcurrency:
    """Separate PostgreSQL transactions against one scratch-database balance.

    ``postgres_db`` keeps one outer transaction, which other connections
    cannot see or lock. These tests commit through ``postgres_engine`` and
    delete only the rows they inserted in ``leave_ledger_it``.
    """

    def test_concurrent_posts_serialize_on_the_balance_row(self, postgres_engine):
        _require_scratch_engine(postgres_engine)
        _clear_ledger_rows(postgres_engine)
        identity = _seed_balance(postgres_engine)
        try:
            outcome = _overlap_posts(
                postgres_engine,
                [
                    _expiry_post(identity["bucket_id"], f"expire-a-{uuid.uuid4()}"),
                    _expiry_post(identity["bucket_id"], f"expire-b-{uuid.uuid4()}"),
                ],
            )
            balance, bucket, count = _read_quantities(postgres_engine, identity)
            assert outcome["ids"][0] != outcome["ids"][1]
            assert count == 2
            assert balance["expired_quantity"] == d("1.0000")
            assert bucket["expired_quantity"] == d("1.0000")
            assert balance["credited_quantity"] == d("2.0000")
            assert bucket["original_quantity"] == d("2.0000")
            assert min(outcome["committed_at"]) >= outcome["release_at"]
            assert outcome["waiter"][1] == "Lock"
            assert outcome["waiter"][2] == "transactionid"
            assert outcome["waiter"][5] == "nc_leave_balance"
            for value in (
                balance["reserved_quantity"],
                balance["used_quantity"],
                balance["expired_quantity"],
                balance["transferred_quantity"],
                balance["written_off_quantity"],
                bucket["reserved_quantity"],
                bucket["used_quantity"],
                bucket["expired_quantity"],
                bucket["transferred_quantity"],
                bucket["written_off_quantity"],
            ):
                assert value >= ZERO
        finally:
            _clear_ledger_rows(postgres_engine)

    def test_concurrent_idempotency_posts_one_movement(self, postgres_engine):
        _require_scratch_engine(postgres_engine)
        _clear_ledger_rows(postgres_engine)
        identity = _seed_balance(postgres_engine)
        shared = _expiry_post(identity["bucket_id"], f"expire-once-{uuid.uuid4()}")
        try:
            outcome = _overlap_posts(postgres_engine, [shared, shared])
            balance, bucket, count = _read_quantities(postgres_engine, identity)
            assert outcome["ids"][0] == outcome["ids"][1]
            assert count == 1
            assert balance["expired_quantity"] == d("0.5000")
            assert bucket["expired_quantity"] == d("0.5000")
            assert outcome["waiter"][1] == "Lock"
            assert outcome["waiter"][2] == "transactionid"
            assert outcome["waiter"][5] == "nc_leave_balance"
        finally:
            _clear_ledger_rows(postgres_engine)

    def test_concurrent_different_movements_both_apply(self, postgres_engine):
        _require_scratch_engine(postgres_engine)
        _clear_ledger_rows(postgres_engine)
        identity = _seed_balance(postgres_engine)
        try:
            outcome = _overlap_posts(
                postgres_engine,
                [
                    _expiry_post(identity["bucket_id"], f"expire-c-{uuid.uuid4()}"),
                    _transfer_post(identity["bucket_id"], f"transfer-c-{uuid.uuid4()}"),
                ],
            )
            balance, bucket, count = _read_quantities(postgres_engine, identity)
            assert outcome["ids"][0] != outcome["ids"][1]
            assert count == 2
            assert balance["expired_quantity"] == d("0.5000")
            assert bucket["expired_quantity"] == d("0.5000")
            assert balance["transferred_quantity"] == d("0.5000")
            assert bucket["transferred_quantity"] == d("0.5000")
            assert balance["credited_quantity"] == d("2.0000")
            assert outcome["waiter"][1] == "Lock"
            assert outcome["waiter"][2] == "transactionid"
            assert outcome["waiter"][5] == "nc_leave_balance"
        finally:
            _clear_ledger_rows(postgres_engine)

    def test_second_transaction_waits_for_the_row_lock(self, postgres_engine):
        _require_scratch_engine(postgres_engine)
        _clear_ledger_rows(postgres_engine)
        identity = _seed_balance(postgres_engine)
        try:
            outcome = _overlap_posts(
                postgres_engine,
                [
                    _expiry_post(identity["bucket_id"], f"expire-d-{uuid.uuid4()}"),
                    _expiry_post(
                        identity["bucket_id"],
                        f"expire-d2-{uuid.uuid4()}",
                        "0.2500",
                    ),
                ],
            )
            _pid, wait_type, wait_event, lock_type, lock_mode, relation = outcome[
                "waiter"
            ]
            balance, bucket, count = _read_quantities(postgres_engine, identity)
            assert wait_type == "Lock"
            assert wait_event == "transactionid"
            assert lock_type == "transactionid"
            assert lock_mode == "ShareLock"
            assert relation == "nc_leave_balance"
            assert min(outcome["committed_at"]) >= outcome["release_at"]
            assert count == 2
            assert balance["expired_quantity"] == d("0.7500")
            assert bucket["expired_quantity"] == d("0.7500")
        finally:
            _clear_ledger_rows(postgres_engine)
