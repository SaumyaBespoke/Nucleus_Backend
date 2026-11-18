"""Year-end expiry and carry-forward on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db`` except the concurrency test, which
commits through ``postgres_engine`` and deletes only the rows it inserted.
Both check ``current_database()`` before writing.
"""

import itertools
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_notification import nc_leave_hr_reviewer, nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_request, nc_leave_request_day
from models.user import nc_user
from services.leave.accrual_service import allocate_upfront
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR
from services.leave.balance_service import validate_balance
from services.leave.commands import execute_command, run_year_end
from services.leave.ledger import LedgerPost, post_transaction, reverse_transaction
from services.leave.request_service import cancel_request, submit_request
from services.leave.year_end_service import YearEndError, process_year_end

_CODES = itertools.count(230000)
ZERO = Decimal("0.0000")
HALF = Decimal("0.5000")
ONE = Decimal("1.0000")
FOUR = Decimal("4.0000")
SIX = Decimal("6.0000")
SEVEN = Decimal("7.0000")
TEN = Decimal("10.0000")
FOURTEEN = Decimal("14.0000")
TWENTY = Decimal("20.0000")
THIRTY = Decimal("30.0000")
THIRTY_FOUR = Decimal("34.0000")
SIXTEEN = Decimal("16.0000")
YEAR = 2026
NEXT = 2027
JANUARY = date(2026, 1, 31)
DECEMBER = date(2026, 12, 31)
NEW_YEAR = date(2027, 1, 1)
MONDAY = date(2026, 3, 2)
FEBRUARY = date(2027, 2, 1)


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    for model in (
        nc_leave_outbox,
        nc_notification,
        nc_leave_hr_reviewer,
        nc_company_holiday,
    ):
        model.__table__.create(connection, checkfirst=True)
    return postgres_db


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 9, 0, tzinfo=timezone.utc)


def _user(session) -> nc_user:
    user = nc_user(user_code=next(_CODES), accessLevel=1, status=1, deleted=False)
    session.add(user)
    session.flush()
    return user


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="YearEnd",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.date_of_joining = date(YEAR, 1, 1)
    return employee


def _policy(session, year: int = YEAR) -> nc_leave_policy:
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(year, 1, 1),
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
    )
    session.add(policy)
    session.flush()
    specs = (
        ("CL", SEVEN, "upfront", "year_start", False, None, 1),
        ("SL", SEVEN, "upfront", "year_start", False, None, 2),
        ("EL", SIXTEEN, "monthly", "month_end", True, THIRTY, 3),
    )
    for code, entitlement, method, timing, carry, cap, sort_order in specs:
        session.add(
            nc_leave_type(
                leave_policy_id=policy.leave_policy_id,
                type_code=code,
                display_name=f"{code} leave",
                annual_entitlement=entitlement,
                credit_method=method,
                prorate_for_new_joiner=True,
                credit_timing=timing,
                allow_carry_forward=carry,
                carry_forward_cap=cap,
                expires_at_leave_year_end=True,
                is_paid=True,
                sort_order=sort_order,
            )
        )
    session.flush()
    return policy


def _office(session) -> nc_EmployeeDetails:
    _policy(session)
    return _employee(session)


def _snapshot(session, employee, type_code: str, year: int = YEAR) -> nc_leave_balance:
    balance = nc_leave_balance(
        job_code=employee.job_code,
        leave_type_id=session.scalars(
            select(nc_leave_type.leave_type_id).where(nc_leave_type.type_code == type_code)
        ).one(),
        type_code=type_code,
        leave_year=year,
    )
    session.add(balance)
    session.flush()
    return balance


def _bucket(session, balance, *, credit_date: date, quantity: Decimal):
    bucket = nc_leave_balance_bucket(
        leave_balance_id=balance.leave_balance_id,
        job_code=balance.job_code,
        leave_type_id=balance.leave_type_id,
        type_code=balance.type_code,
        leave_year=balance.leave_year,
        source="monthly_accrual",
        credit_date=credit_date,
        accrual_period=credit_date,
        original_quantity=quantity,
        idempotency_key=f"seed:{balance.leave_balance_id}:{credit_date.isoformat()}",
    )
    session.add(bucket)
    session.flush()
    post_transaction(
        session,
        LedgerPost(
            entry_type="monthly_accrual",
            idempotency_key=bucket.idempotency_key,
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=quantity,
        ),
    )
    return bucket


def _balance(session, job_code, type_code: str, year: int) -> nc_leave_balance:
    balance = session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == year,
        )
    ).one()
    session.refresh(balance)
    return balance


def _buckets(session, job_code, type_code: str, year: int):
    rows = list(
        session.scalars(
            select(nc_leave_balance_bucket)
            .where(
                nc_leave_balance_bucket.job_code == job_code,
                nc_leave_balance_bucket.type_code == type_code,
                nc_leave_balance_bucket.leave_year == year,
            )
            .order_by(
                nc_leave_balance_bucket.credit_date,
                nc_leave_balance_bucket.leave_balance_bucket_id,
            )
        ).all()
    )
    for row in rows:
        session.refresh(row)
    return rows


def _movements(session, job_code, entry_type: str):
    return list(
        session.scalars(
            select(nc_leave_transaction).where(
                nc_leave_transaction.job_code == job_code,
                nc_leave_transaction.entry_type == entry_type,
            )
        ).all()
    )


def _guard(session):
    calls: list[str] = []
    commit = session.commit
    rollback = session.rollback

    def _commit(*args, **kwargs):
        calls.append("commit")
        return commit(*args, **kwargs)

    def _rollback(*args, **kwargs):
        calls.append("rollback")
        return rollback(*args, **kwargs)

    session.commit = _commit
    session.rollback = _rollback
    return calls, commit, rollback


def test_el_carries_thirty_and_expires_four_from_the_newest_credits(db):
    employee = _office(db)
    balance = _snapshot(db, employee, "EL")
    older = _bucket(db, balance, credit_date=JANUARY, quantity=TWENTY)
    newer = _bucket(db, balance, credit_date=DECEMBER, quantity=FOURTEEN)
    calls, commit, rollback = _guard(db)
    try:
        result = process_year_end(
            db, job_code=employee.job_code, type_code="EL", leave_year=YEAR
        )
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    assert result.status == "processed"
    assert result.expired_quantity == FOUR
    assert result.carried_quantity == THIRTY
    db.refresh(older)
    db.refresh(newer)
    assert older.expired_quantity == ZERO
    assert older.transferred_quantity == TWENTY
    assert older.reserved_quantity == ZERO
    assert newer.expired_quantity == FOUR
    assert newer.transferred_quantity == TEN
    assert older.expiry_processed_at is not None
    assert newer.expiry_processed_at is not None
    assert {row.idempotency_key for row in _movements(db, employee.job_code, "expiry")} == {
        f"expire-cap:{newer.leave_balance_bucket_id}:{YEAR}"
    }
    carried = _buckets(db, employee.job_code, "EL", NEXT)
    assert len(carried) == 2
    by_source = {row.source_bucket_id: row for row in carried}
    assert by_source[older.leave_balance_bucket_id].original_quantity == TWENTY
    assert by_source[older.leave_balance_bucket_id].source_credit_date == JANUARY
    assert by_source[newer.leave_balance_bucket_id].original_quantity == TEN
    assert by_source[newer.leave_balance_bucket_id].source_credit_date == DECEMBER
    assert {row.credit_date for row in carried} == {NEW_YEAR}
    assert {row.applied_cap_quantity for row in carried} == {THIRTY}
    closed = _balance(db, employee.job_code, "EL", YEAR)
    opened = _balance(db, employee.job_code, "EL", NEXT)
    assert closed.expired_quantity == FOUR
    assert closed.transferred_quantity == THIRTY
    assert closed.available_quantity == ZERO
    assert opened.credited_quantity == THIRTY
    assert opened.carried_in_quantity == THIRTY
    assert opened.available_quantity == THIRTY
    validate_balance(db, closed)
    validate_balance(db, opened)


def test_reserved_el_stays_on_the_source_bucket(db):
    employee = _office(db)
    balance = _snapshot(db, employee, "EL")
    bucket = _bucket(db, balance, credit_date=JANUARY, quantity=Decimal("2.0000"))
    submit_request(
        db,
        member_id=employee.user_id,
        type_code="EL",
        start_date=MONDAY,
        end_date=MONDAY,
        portion="first_half",
        submitted_at=_at(MONDAY),
    )
    result = process_year_end(
        db, job_code=employee.job_code, type_code="EL", leave_year=YEAR
    )

    db.refresh(bucket)
    assert result.carried_quantity == Decimal("1.5000")
    assert result.expired_quantity == ZERO
    assert bucket.reserved_quantity == HALF
    assert bucket.transferred_quantity == Decimal("1.5000")
    assert bucket.expired_quantity == ZERO
    assert bucket.available_quantity == ZERO
    carried = _buckets(db, employee.job_code, "EL", NEXT)
    assert len(carried) == 1
    assert carried[0].original_quantity == Decimal("1.5000")
    assert carried[0].source_bucket_id == bucket.leave_balance_bucket_id


def test_cl_available_quantity_expires(db):
    employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    result = process_year_end(
        db, job_code=employee.job_code, type_code="CL", leave_year=YEAR
    )
    balance = _balance(db, employee.job_code, "CL", YEAR)
    bucket = _buckets(db, employee.job_code, "CL", YEAR)[0]
    assert result.status == "processed"
    assert result.expired_quantity == SEVEN
    assert result.carried_quantity == ZERO
    assert balance.expired_quantity == SEVEN
    assert balance.available_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert bucket.expired_quantity == SEVEN
    assert bucket.expiry_processed_at is not None
    assert _buckets(db, employee.job_code, "CL", NEXT) == []
    validate_balance(db, balance)


def test_sl_available_quantity_expires(db):
    employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "SL")
    result = process_year_end(
        db, job_code=employee.job_code, type_code="SL", leave_year=YEAR
    )
    balance = _balance(db, employee.job_code, "SL", YEAR)
    assert result.expired_quantity == SEVEN
    assert result.carried_quantity == ZERO
    assert balance.expired_quantity == SEVEN
    assert balance.available_quantity == ZERO
    assert _movements(db, employee.job_code, "carry_forward_out") == []
    validate_balance(db, balance)


def test_release_after_expiry_does_not_restore_available_balance(db):
    employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    submitted = submit_request(
        db,
        member_id=employee.user_id,
        type_code="CL",
        start_date=MONDAY,
        end_date=MONDAY,
        portion="full",
        submitted_at=_at(MONDAY),
    )
    process_year_end(db, job_code=employee.job_code, type_code="CL", leave_year=YEAR)
    held = _balance(db, employee.job_code, "CL", YEAR)
    assert held.reserved_quantity == ONE
    assert held.expired_quantity == SIX
    assert held.available_quantity == ZERO

    cancel_request(
        db,
        leave_request_code=submitted.leave_request_code,
        actor_user_id=employee.user_id,
        session_ids=[item.leave_request_day_id for item in submitted.sessions],
        reason="released after expiry",
        as_of=MONDAY,
    )

    released = _balance(db, employee.job_code, "CL", YEAR)
    releases = _movements(db, employee.job_code, "reservation_release")
    assert sum(row.reserved_delta for row in releases) == -ONE
    assert sum(row.expired_delta for row in releases) == ONE
    assert released.reserved_quantity == ZERO
    assert released.expired_quantity == SEVEN
    assert released.available_quantity == ZERO
    validate_balance(db, released)


def test_second_year_end_run_does_not_duplicate_movements(db):
    employee = _office(db)
    balance = _snapshot(db, employee, "EL")
    _bucket(db, balance, credit_date=JANUARY, quantity=TWENTY)
    _bucket(db, balance, credit_date=DECEMBER, quantity=FOURTEEN)
    first = process_year_end(
        db, job_code=employee.job_code, type_code="EL", leave_year=YEAR
    )
    expiry_ids = {
        row.leave_transaction_id for row in _movements(db, employee.job_code, "expiry")
    }
    carry_ids = {
        row.leave_balance_bucket_id
        for row in _buckets(db, employee.job_code, "EL", NEXT)
    }
    second = process_year_end(
        db, job_code=employee.job_code, type_code="EL", leave_year=YEAR
    )

    assert first.status == "processed"
    assert second.status == "replayed"
    assert second.expired_quantity == ZERO
    assert second.carried_quantity == ZERO
    assert {
        row.leave_transaction_id for row in _movements(db, employee.job_code, "expiry")
    } == expiry_ids
    assert {
        row.leave_balance_bucket_id
        for row in _buckets(db, employee.job_code, "EL", NEXT)
    } == carry_ids
    assert len(_movements(db, employee.job_code, "carry_forward_in")) == 2
    assert len(_movements(db, employee.job_code, "carry_forward_out")) == 2
    opened = _balance(db, employee.job_code, "EL", NEXT)
    assert opened.credited_quantity == THIRTY
    assert opened.available_quantity == THIRTY


def test_carry_forward_buckets_keep_the_source_and_january_credit_date(db):
    employee = _office(db)
    balance = _snapshot(db, employee, "EL")
    first = _bucket(db, balance, credit_date=date(YEAR, 3, 31), quantity=TEN)
    second = _bucket(db, balance, credit_date=date(YEAR, 6, 30), quantity=TEN)
    third = _bucket(db, balance, credit_date=date(YEAR, 9, 30), quantity=TEN)
    process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=YEAR)

    carried = _buckets(db, employee.job_code, "EL", NEXT)
    assert len(carried) == 3
    assert {row.credit_date for row in carried} == {NEW_YEAR}
    assert {row.source_bucket_id for row in carried} == {
        first.leave_balance_bucket_id,
        second.leave_balance_bucket_id,
        third.leave_balance_bucket_id,
    }
    assert {row.source_credit_date for row in carried} == {
        date(YEAR, 3, 31),
        date(YEAR, 6, 30),
        date(YEAR, 9, 30),
    }
    assert sum(row.original_quantity for row in carried) == THIRTY
    assert _movements(db, employee.job_code, "expiry") == []


def test_fifo_consumes_january_carry_before_later_monthly_credit(db):
    employee = _office(db)
    balance = _snapshot(db, employee, "EL")
    _bucket(db, balance, credit_date=JANUARY, quantity=TWENTY)
    _bucket(db, balance, credit_date=DECEMBER, quantity=FOURTEEN)
    process_year_end(db, job_code=employee.job_code, type_code="EL", leave_year=YEAR)
    opened = _balance(db, employee.job_code, "EL", NEXT)
    monthly = nc_leave_balance_bucket(
        leave_balance_id=opened.leave_balance_id,
        job_code=employee.job_code,
        leave_type_id=opened.leave_type_id,
        type_code="EL",
        leave_year=NEXT,
        source="monthly_accrual",
        credit_date=date(NEXT, 1, 31),
        accrual_period=date(NEXT, 1, 31),
        original_quantity=Decimal("1.3333"),
        idempotency_key=f"seed-monthly:{employee.job_code}",
    )
    db.add(monthly)
    db.flush()
    post_transaction(
        db,
        LedgerPost(
            entry_type="monthly_accrual",
            idempotency_key=monthly.idempotency_key,
            leave_balance_bucket_id=monthly.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=Decimal("1.3333"),
        ),
    )
    submitted = submit_request(
        db,
        member_id=employee.user_id,
        type_code="EL",
        start_date=FEBRUARY,
        end_date=FEBRUARY,
        portion="first_half",
        submitted_at=_at(FEBRUARY),
    )
    day_id = submitted.sessions[0].leave_request_day_id
    allocation = db.scalars(
        select(nc_leave_allocation).where(
            nc_leave_allocation.leave_request_day_id == day_id
        )
    ).one()
    chosen = db.get(nc_leave_balance_bucket, allocation.leave_balance_bucket_id)
    assert chosen.source == "carry_forward"
    assert chosen.credit_date == NEW_YEAR
    assert chosen.leave_balance_bucket_id != monthly.leave_balance_bucket_id
    validate_balance(db, _balance(db, employee.job_code, "EL", NEXT))


def _reverse_opening(session, bucket) -> None:
    credit = session.scalars(
        select(nc_leave_transaction).where(
            nc_leave_transaction.leave_balance_bucket_id
            == bucket.leave_balance_bucket_id,
            nc_leave_transaction.reverses_transaction_id.is_(None),
            nc_leave_transaction.entry_type.in_(("upfront_credit", "monthly_accrual")),
        )
    ).one()
    reverse_transaction(
        session,
        transaction_id=credit.leave_transaction_id,
        idempotency_key=f"reverse:{credit.leave_transaction_id}",
        actor_kind="system",
    )


def test_fully_reversed_credit_is_not_expired_or_carried(db):
    employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    bucket = _buckets(db, employee.job_code, "CL", YEAR)[0]
    _reverse_opening(db, bucket)

    result = process_year_end(
        db, job_code=employee.job_code, type_code="CL", leave_year=YEAR
    )

    db.refresh(bucket)
    balance = _balance(db, employee.job_code, "CL", YEAR)
    assert result.status == "processed"
    assert result.expired_quantity == ZERO
    assert result.carried_quantity == ZERO
    assert bucket.original_quantity == SEVEN
    assert bucket.available_quantity == SEVEN
    assert bucket.expired_quantity == ZERO
    assert bucket.transferred_quantity == ZERO
    assert bucket.expiry_processed_at is not None
    assert balance.credited_quantity == ZERO
    assert balance.expired_quantity == ZERO
    assert balance.available_quantity == ZERO
    assert _movements(db, employee.job_code, "expiry") == []
    assert _movements(db, employee.job_code, "carry_forward_out") == []
    assert _buckets(db, employee.job_code, "CL", NEXT) == []
    validate_balance(db, balance)


def test_partially_reversed_credits_leave_only_the_remaining_quantity(db):
    employee = _office(db)
    balance = _snapshot(db, employee, "EL")
    older = _bucket(db, balance, credit_date=JANUARY, quantity=TWENTY)
    reversed_bucket = _bucket(
        db, balance, credit_date=date(YEAR, 6, 30), quantity=FOURTEEN
    )
    newer = _bucket(db, balance, credit_date=DECEMBER, quantity=SIXTEEN)
    _reverse_opening(db, reversed_bucket)
    db.refresh(reversed_bucket)
    assert reversed_bucket.available_quantity == FOURTEEN

    result = process_year_end(
        db, job_code=employee.job_code, type_code="EL", leave_year=YEAR
    )

    db.refresh(older)
    db.refresh(reversed_bucket)
    db.refresh(newer)
    assert result.expired_quantity == SIX
    assert result.carried_quantity == THIRTY
    assert older.expired_quantity == ZERO
    assert older.transferred_quantity == TWENTY
    assert reversed_bucket.expired_quantity == ZERO
    assert reversed_bucket.transferred_quantity == ZERO
    assert reversed_bucket.original_quantity == FOURTEEN
    assert newer.expired_quantity == SIX
    assert newer.transferred_quantity == TEN
    carried = _buckets(db, employee.job_code, "EL", NEXT)
    assert {row.source_bucket_id for row in carried} == {
        older.leave_balance_bucket_id,
        newer.leave_balance_bucket_id,
    }
    assert sum(row.original_quantity for row in carried) == THIRTY
    closed = _balance(db, employee.job_code, "EL", YEAR)
    opened = _balance(db, employee.job_code, "EL", NEXT)
    assert closed.expired_quantity == SIX
    assert closed.transferred_quantity == THIRTY
    assert opened.credited_quantity == THIRTY
    assert opened.available_quantity == THIRTY
    validate_balance(db, closed)
    validate_balance(db, opened)


def test_year_bounds_match_and_keep_the_next_year_in_range(db):
    employee = _employee(db)
    for leave_year in (MIN_LEAVE_YEAR - 1, MAX_LEAVE_YEAR):
        with pytest.raises(YearEndError, match="2000 to 9998"):
            process_year_end(
                db,
                job_code=employee.job_code,
                type_code="EL",
                leave_year=leave_year,
            )
        with pytest.raises(ValueError, match="2000 to 9998"):
            run_year_end(db, leave_year)

    absent = process_year_end(
        db, job_code=employee.job_code, type_code="EL", leave_year=MIN_LEAVE_YEAR
    )
    assert absent.status == "absent"
    assert _buckets(db, employee.job_code, "EL", MIN_LEAVE_YEAR + 1) == []

    _policy(db, MAX_LEAVE_YEAR - 1)
    balance = _snapshot(db, employee, "EL", MAX_LEAVE_YEAR - 1)
    _bucket(
        db,
        balance,
        credit_date=date(MAX_LEAVE_YEAR - 1, 12, 31),
        quantity=ONE,
    )
    carried = process_year_end(
        db,
        job_code=employee.job_code,
        type_code="EL",
        leave_year=MAX_LEAVE_YEAR - 1,
    )
    assert carried.status == "processed"
    assert carried.carried_quantity == ONE
    opened = _balance(db, employee.job_code, "EL", MAX_LEAVE_YEAR)
    assert opened.leave_year == MAX_LEAVE_YEAR
    assert opened.credited_quantity == ONE
    assert (
        db.scalars(
            select(nc_leave_balance).where(
                nc_leave_balance.job_code == employee.job_code,
                nc_leave_balance.leave_year > MAX_LEAVE_YEAR,
            )
        ).all()
        == []
    )
    replayed = run_year_end(db, MAX_LEAVE_YEAR - 1)
    assert {
        item.status
        for item in replayed
        if item.job_code == employee.job_code and item.type_code == "EL"
    } == {"replayed"}


def test_inconsistent_source_rolls_back_without_partial_writes(db):
    employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    db.execute(
        delete(nc_leave_transaction).where(
            nc_leave_transaction.job_code == employee.job_code
        )
    )
    db.flush()
    with pytest.raises(YearEndError, match="credit ledger entry is missing"):
        process_year_end(db, job_code=employee.job_code, type_code="CL", leave_year=YEAR)

    bucket = _buckets(db, employee.job_code, "CL", YEAR)[0]
    assert bucket.expiry_processed_at is None
    assert bucket.expired_quantity == ZERO
    assert _movements(db, employee.job_code, "expiry") == []
    assert _buckets(db, employee.job_code, "CL", NEXT) == []


def test_year_end_command_replays_without_committing(db):
    employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    calls, commit, rollback = _guard(db)
    try:
        first = run_year_end(db, YEAR)
        second = run_year_end(db, YEAR)
        assert calls == []
    finally:
        db.commit = commit
        db.rollback = rollback

    statuses = {
        (item.type_code, item.status)
        for item in first
        if item.job_code == employee.job_code
    }
    assert ("CL", "processed") in statuses
    assert ("SL", "absent") in statuses
    assert ("EL", "absent") in statuses
    replayed = {
        item.status
        for item in second
        if item.job_code == employee.job_code and item.type_code == "CL"
    }
    assert replayed == {"replayed"}
    def _refuse_database():
        raise AssertionError("scheduled command opened a database")

    with pytest.raises(AssertionError, match="opened a database"):
        execute_command(
            ["year-end", "--year", str(YEAR)],
            session_factory=_refuse_database,
        )


def test_concurrent_year_end_posts_one_expiry(postgres_engine):
    with postgres_engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (nc_leave_outbox, nc_notification, nc_leave_hr_reviewer, nc_company_holiday):
            model.__table__.create(connection, checkfirst=True)

    identity = _seed_casual(postgres_engine)
    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            results["first"] = process_year_end(
                session,
                job_code=identity["job_code"],
                type_code="CL",
                leave_year=YEAR,
            )
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding year-end was not released")
            session.commit()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
            holder_ready.set()
        finally:
            session.close()
            connection.close()

    def _wait() -> None:
        if not holder_ready.wait(15):
            errors.append(TimeoutError("the holding year-end did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        waiter_starting.set()
        try:
            results["second"] = process_year_end(
                session,
                job_code=identity["job_code"],
                type_code="CL",
                leave_year=YEAR,
            )
            session.commit()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            connection.close()

    holder = threading.Thread(target=_hold)
    waiter = threading.Thread(target=_wait)
    try:
        holder.start()
        assert holder_ready.wait(15)
        waiter.start()
        assert waiter_starting.wait(15)
        waiter_lock = _await_balance_lock(postgres_engine)
        assert waiter_lock[1] == "Lock"
        assert waiter_lock[2] == "transactionid"
        assert waiter_lock[3] == "transactionid"
        assert waiter_lock[4] == "ShareLock"
        assert waiter_lock[5] == "nc_leave_balance"
        release_holder.set()
        holder.join(20)
        waiter.join(20)
        assert not holder.is_alive()
        assert not waiter.is_alive()
        assert errors == []
        assert results["first"].status == "processed"
        assert results["second"].status == "replayed"
        session, connection = _connected(postgres_engine)
        try:
            expiries = _movements(session, identity["job_code"], "expiry")
            assert len(expiries) == 1
            assert expiries[0].expired_delta == SEVEN
            assert expiries[0].reserved_delta == ZERO
            balance = _balance(session, identity["job_code"], "CL", YEAR)
            assert balance.expired_quantity == SEVEN
            assert balance.available_quantity == ZERO
            assert balance.reserved_quantity == ZERO
        finally:
            session.close()
            connection.close()
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_seed(postgres_engine, identity)


def _await_balance_lock(engine) -> tuple:
    """Poll until the second close waits on the open snapshot lock.

    PostgreSQL reports that wait as an ungranted ``transactionid`` ShareLock.
    ``pg_stat_activity.query`` is truncated before ``FOR UPDATE``, so the
    waiting statement is identified by its balance-table select list.
    """

    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(
                f"Lock observer is not connected to nucleus_alembic_scratch. "
                f"Refusing database {current!r}.",
                pytrace=False,
            )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            rows = connection.execute(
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
                     AND waiting_lock.mode = 'ShareLock'
                    JOIN pg_locks AS held_lock
                      ON held_lock.locktype = 'transactionid'
                     AND held_lock.transactionid = waiting_lock.transactionid
                     AND held_lock.granted
                     AND held_lock.mode = 'ExclusiveLock'
                     AND held_lock.pid <> blocked.pid
                    JOIN pg_locks AS holder_row
                      ON holder_row.pid = held_lock.pid
                     AND holder_row.granted
                     AND holder_row.locktype = 'relation'
                     AND holder_row.mode = 'RowShareLock'
                    JOIN pg_class AS relation ON relation.oid = holder_row.relation
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE blocked.datname = current_database()
                      AND blocked.wait_event_type = 'Lock'
                      AND blocked.wait_event = 'transactionid'
                      AND namespace.nspname = 'leave_ledger_it'
                      AND relation.relname = 'nc_leave_balance'
                      AND blocked.query LIKE 'SELECT leave_ledger_it.nc_leave_balance.%'
                    """
                )
            ).all()
            if rows:
                return rows[0]
            time.sleep(0.02)
        pytest.fail(
            "second year-end did not wait on the open nc_leave_balance row lock",
            pytrace=False,
        )
    finally:
        connection.close()


def _connected(engine) -> tuple[Session, object]:
    connection = engine.connect()
    session = Session(bind=connection)
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        session.close()
        connection.close()
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)
    return session, connection


def _seed_casual(engine) -> dict:
    session, connection = _connected(engine)
    try:
        policy = _policy(session)
        employee = _employee(session)
        allocate_upfront(session, employee.job_code, YEAR, "CL")
        identity = {
            "job_code": employee.job_code,
            "user_id": employee.user_id,
            "policy_id": policy.leave_policy_id,
        }
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_seed(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        job = identity["job_code"]
        session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.job_code == job))
        session.execute(
            delete(nc_leave_transaction).where(nc_leave_transaction.job_code == job)
        )
        session.execute(
            delete(nc_leave_balance_bucket).where(
                nc_leave_balance_bucket.job_code == job,
                nc_leave_balance_bucket.source_bucket_id.is_not(None),
            )
        )
        session.execute(
            delete(nc_leave_balance_bucket).where(nc_leave_balance_bucket.job_code == job)
        )
        session.execute(delete(nc_leave_balance).where(nc_leave_balance.job_code == job))
        session.execute(
            delete(nc_leave_type).where(
                nc_leave_type.leave_policy_id == identity["policy_id"]
            )
        )
        session.execute(
            delete(nc_leave_policy).where(
                nc_leave_policy.leave_policy_id == identity["policy_id"]
            )
        )
        session.execute(delete(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == job))
        session.execute(delete(nc_user).where(nc_user.user_id == identity["user_id"]))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()
