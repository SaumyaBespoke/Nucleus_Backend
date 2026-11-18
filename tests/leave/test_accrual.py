"""Accrual and upfront allocation on nucleus_alembic_scratch.

PostgreSQL tests use ``postgres_db``. That fixture reads ``TEST_DATABASE_URL``
only and checks ``current_database()`` before the test writes.
"""

import calendar
import itertools
import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_outbox
from models.leave_policy import nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave import accrual_service
from services.leave.accrual_service import (
    AccrualError,
    AccrualReferenceError,
    accrue_month,
    allocate_upfront,
)
from services.leave.balance_service import validate_balance
from services.leave.commands import execute_command, run_accrue, run_upfront
from services.leave.quantities import (
    earned_leave_credit,
    earned_leave_cumulative,
    prorate_upfront,
)

_CODES = itertools.count(120000)
ZERO = Decimal("0.0000")
SEVEN = Decimal("7.0000")
SIXTEEN = Decimal("16.0000")
YEAR = 2026


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    nc_leave_outbox.__table__.create(connection, checkfirst=True)
    schemas = postgres_db.execute(
        text(
            "SELECT n.nspname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = 'nc_leave_outbox'"
        )
    ).scalars().all()
    assert schemas == ["leave_ledger_it"]
    return postgres_db


def _user(session) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=1,
        status=1,
        deleted=False,
    )
    session.add(user)
    session.flush()
    return user


def _employee(session, *, deleted: bool | None = False) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Accrual",
        deleted=deleted,
    )
    session.add(employee)
    session.flush()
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
        ("EL", SIXTEEN, "monthly", "month_end", True, Decimal("30.0000"), 3),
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


def _join(employee: nc_EmployeeDetails, joining: date, last_working: date | None = None):
    employee.date_of_joining = joining
    employee.last_working_date = last_working


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _buckets(session, job_code, type_code: str | None = None) -> list[nc_leave_balance_bucket]:
    statement = select(nc_leave_balance_bucket).where(
        nc_leave_balance_bucket.job_code == job_code
    )
    if type_code is not None:
        statement = statement.where(nc_leave_balance_bucket.type_code == type_code)
    return list(session.scalars(statement).all())


def _transactions(session, job_code) -> list[nc_leave_transaction]:
    return list(
        session.scalars(
            select(nc_leave_transaction).where(nc_leave_transaction.job_code == job_code)
        ).all()
    )


def _outbox_rows(session, job_code) -> list[nc_leave_outbox]:
    return list(
        session.scalars(
            select(nc_leave_outbox).where(nc_leave_outbox.job_code == job_code)
        ).all()
    )


def _balance(session, job_code, type_code: str) -> nc_leave_balance:
    return session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == YEAR,
        )
    ).one()


def test_january_and_december_upfront_proration(db):
    _policy(db)
    january = _employee(db)
    december = _employee(db)
    _join(january, date(YEAR, 1, 31))
    _join(december, date(YEAR, 12, 15))

    january_cl = allocate_upfront(db, january.job_code, YEAR, "CL")
    january_sl = allocate_upfront(db, january.job_code, YEAR, "SL")
    december_cl = allocate_upfront(db, december.job_code, YEAR, "CL")
    december_sl = allocate_upfront(db, december.job_code, YEAR, "SL")

    assert january_cl.quantity == SEVEN
    assert january_sl.quantity == SEVEN
    assert december_cl.quantity == prorate_upfront(SEVEN, date(YEAR, 12, 15), YEAR)
    assert december_sl.quantity == december_cl.quantity
    assert december_cl.quantity == Decimal("0.5833")
    assert december_cl.quantity != SEVEN


def test_upfront_posts_bucket_ledger_and_outbox(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 3, 15))

    posted = allocate_upfront(db, employee.job_code, YEAR, "CL")

    buckets = _buckets(db, employee.job_code, "CL")
    transactions = _transactions(db, employee.job_code)
    events = _outbox_rows(db, employee.job_code)
    balance = _balance(db, employee.job_code, "CL")
    validate_balance(db, balance)
    assert posted.status == "posted"
    assert len(buckets) == 1
    assert buckets[0].source == "upfront"
    assert buckets[0].credit_date == date(YEAR, 1, 1)
    assert buckets[0].accrual_period == date(YEAR, 1, 1)
    assert buckets[0].original_quantity == prorate_upfront(SEVEN, date(YEAR, 3, 15), YEAR)
    assert buckets[0].idempotency_key == f"upfront:{employee.job_code}:CL:{YEAR}"
    assert len(transactions) == 1
    assert transactions[0].entry_type == "upfront_credit"
    assert transactions[0].credited_delta == buckets[0].original_quantity
    assert transactions[0].actor_kind == "system"
    assert transactions[0].actor_user_id is None
    assert transactions[0].idempotency_key == buckets[0].idempotency_key
    assert len(events) == 1
    assert events[0].event_type == "leave_accrued"
    assert events[0].status == "pending"
    assert events[0].idempotency_key == (
        f"leave_accrued:{employee.job_code}:CL:{date(YEAR, 1, 1).isoformat()}"
    )
    assert type(balance.credited_quantity) is Decimal
    assert balance.credited_quantity == buckets[0].original_quantity
    assert balance.available_quantity == buckets[0].original_quantity


def test_second_upfront_command_does_not_duplicate(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1))
    calls = []
    commit = db.commit

    def _commit(*args, **kwargs):
        calls.append("commit")
        return commit(*args, **kwargs)

    db.commit = _commit
    try:
        first = run_upfront(db, YEAR)
        second = run_upfront(db, YEAR)
    finally:
        db.commit = commit

    buckets = _buckets(db, employee.job_code)
    balance = _balance(db, employee.job_code, "CL")
    own_first = [item for item in first if item.job_code == employee.job_code]
    own_second = [item for item in second if item.job_code == employee.job_code]
    assert calls == []
    assert [item.status for item in own_first] == ["posted", "posted"]
    assert [item.status for item in own_second] == ["replayed", "replayed"]
    assert len(buckets) == 2
    assert len(_transactions(db, employee.job_code)) == 2
    assert len(_outbox_rows(db, employee.job_code)) == 2
    assert balance.credited_quantity == SEVEN
    validate_balance(db, balance)


def test_upfront_is_not_reduced_when_the_employee_leaves(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1), date(YEAR, 3, 15))

    posted = allocate_upfront(db, employee.job_code, YEAR, "SL")

    assert posted.quantity == SEVEN
    assert _balance(db, employee.job_code, "SL").credited_quantity == SEVEN


def test_null_joining_date_skips_allocation(db):
    _policy(db)
    employee = _employee(db)

    upfront = allocate_upfront(db, employee.job_code, YEAR, "CL")
    accrued = accrue_month(
        db,
        employee.job_code,
        _month_end(YEAR, 1),
        as_of=_month_end(YEAR, 1),
    )

    assert upfront.status == "skipped"
    assert upfront.reason == "date_of_joining is null"
    assert accrued.status == "skipped"
    assert accrued.reason == "date_of_joining is null"
    assert _buckets(db, employee.job_code) == []
    assert _transactions(db, employee.job_code) == []
    assert _outbox_rows(db, employee.job_code) == []


def test_monthly_accrual_totals_sixteen(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1))
    as_of = date(YEAR, 12, 31)

    posted = [
        accrue_month(db, employee.job_code, _month_end(YEAR, month), as_of=as_of)
        for month in range(1, 13)
    ]

    quantities = [item.quantity for item in posted]
    balance = _balance(db, employee.job_code, "EL")
    validate_balance(db, balance)
    assert quantities == [earned_leave_credit(month) for month in range(1, 13)]
    assert sum(quantities, ZERO) == SIXTEEN
    assert balance.credited_quantity == SIXTEEN
    assert len(_buckets(db, employee.job_code, "EL")) == 12
    january = next(
        bucket
        for bucket in _buckets(db, employee.job_code, "EL")
        if bucket.accrual_period == _month_end(YEAR, 1)
    )
    assert january.source == "monthly_accrual"
    assert january.credit_date == _month_end(YEAR, 1)
    assert january.original_quantity == Decimal("1.3333")
    assert _transactions(db, employee.job_code)[0].entry_type == "monthly_accrual"


def test_march_joiner_accrues_from_march_through_december(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 3, 15))
    as_of = date(YEAR, 12, 31)

    outcomes = [
        accrue_month(db, employee.job_code, _month_end(YEAR, month), as_of=as_of)
        for month in range(1, 13)
    ]

    skipped = [item for item in outcomes if item.status == "skipped"]
    posted = [item for item in outcomes if item.status == "posted"]
    balance = _balance(db, employee.job_code, "EL")
    validate_balance(db, balance)
    assert [item.accrual_period.month for item in skipped] == [1, 2]
    assert skipped[0].reason == "joined after the accrual period"
    assert posted[0].accrual_period == _month_end(YEAR, 3)
    assert posted[0].quantity == Decimal("1.3333")
    assert sum((item.quantity for item in posted), ZERO) == SIXTEEN - earned_leave_cumulative(2)
    assert balance.credited_quantity == Decimal("13.3333")
    assert len(_buckets(db, employee.job_code, "EL")) == 10


def test_joining_on_month_end_is_eligible(db):
    _policy(db)
    on_time = _employee(db)
    too_late = _employee(db)
    period = _month_end(YEAR, 3)
    _join(on_time, period)
    _join(too_late, date(YEAR, 4, 1))

    eligible = accrue_month(db, on_time.job_code, period, as_of=period)
    ineligible = accrue_month(db, too_late.job_code, period, as_of=period)

    assert eligible.status == "posted"
    assert eligible.quantity == earned_leave_credit(3)
    assert ineligible.status == "skipped"
    assert ineligible.reason == "joined after the accrual period"
    assert _buckets(db, too_late.job_code) == []


def test_last_working_date_excludes_an_incomplete_month(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1), date(YEAR, 3, 15))
    as_of = date(YEAR, 12, 31)

    january = accrue_month(db, employee.job_code, _month_end(YEAR, 1), as_of=as_of)
    february = accrue_month(db, employee.job_code, _month_end(YEAR, 2), as_of=as_of)
    march = accrue_month(db, employee.job_code, _month_end(YEAR, 3), as_of=as_of)

    assert january.status == "posted"
    assert february.status == "posted"
    assert march.status == "skipped"
    assert march.reason == "left before month-end"
    assert sorted(bucket.accrual_period.month for bucket in _buckets(db, employee.job_code, "EL")) == [
        1,
        2,
    ]


def test_last_working_date_on_month_end_accrues(db):
    _policy(db)
    employee = _employee(db)
    period = _month_end(YEAR, 3)
    _join(employee, date(YEAR, 1, 1), period)

    posted = accrue_month(db, employee.job_code, period, as_of=period)

    assert posted.status == "posted"
    assert posted.quantity == earned_leave_credit(3)


def test_second_monthly_accrual_does_not_duplicate(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1))
    period = _month_end(YEAR, 2)

    first = run_accrue(db, period, as_of=period)
    credited = _balance(db, employee.job_code, "EL").credited_quantity
    second = run_accrue(db, period, as_of=period)
    own_first = next(item for item in first if item.job_code == employee.job_code)
    own_second = next(item for item in second if item.job_code == employee.job_code)

    assert own_first.status == "posted"
    assert own_first.quantity == Decimal("1.3334")
    assert own_second.status == "replayed"
    assert own_second.quantity == own_first.quantity
    assert len(_buckets(db, employee.job_code, "EL")) == 1
    assert len(_transactions(db, employee.job_code)) == 1
    assert len(_outbox_rows(db, employee.job_code)) == 1
    assert _balance(db, employee.job_code, "EL").credited_quantity == credited
    validate_balance(db, _balance(db, employee.job_code, "EL"))


def test_unique_conflict_during_insert_is_replayed(db, monkeypatch):
    """A lost lookup that then hits the unique key is a replay.

    Two transactions can both miss the bucket and one insert then loses the
    unique index. This test opens that window on PostgreSQL: the first lookup
    is hidden, the insert conflicts with the row already stored, and the
    service must report the retrieved bucket as replayed.
    """

    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1))
    first = allocate_upfront(db, employee.job_code, YEAR, "CL")
    credited = _balance(db, employee.job_code, "CL").credited_quantity
    real_lookup = accrual_service._bucket_by_key
    hidden = {"used": False}

    def _hide_the_existing_bucket_once(session, idempotency_key):
        if not hidden["used"]:
            hidden["used"] = True
            return None
        return real_lookup(session, idempotency_key)

    monkeypatch.setattr(
        accrual_service, "_bucket_by_key", _hide_the_existing_bucket_once
    )

    second = allocate_upfront(db, employee.job_code, YEAR, "CL")

    assert first.status == "posted"
    assert second.status == "replayed"
    assert second.leave_balance_bucket_id == first.leave_balance_bucket_id
    assert second.quantity == first.quantity
    assert len(_buckets(db, employee.job_code, "CL")) == 1
    assert len(_transactions(db, employee.job_code)) == 1
    assert len(_outbox_rows(db, employee.job_code)) == 1
    assert _balance(db, employee.job_code, "CL").credited_quantity == credited
    validate_balance(db, _balance(db, employee.job_code, "CL"))


def test_rollback_leaves_no_accrual(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 1, 1))

    with pytest.raises(RuntimeError, match="stop"):
        with db.begin_nested():
            allocate_upfront(db, employee.job_code, YEAR, "CL")
            accrue_month(
                db,
                employee.job_code,
                _month_end(YEAR, 1),
                as_of=_month_end(YEAR, 1),
            )
            raise RuntimeError("stop")

    assert _buckets(db, employee.job_code) == []
    assert _transactions(db, employee.job_code) == []
    assert _outbox_rows(db, employee.job_code) == []
    assert db.get(nc_EmployeeDetails, employee.job_code) is not None
    assert db.in_transaction()


def test_a_month_that_has_not_ended_is_skipped(db):
    _policy(db)
    employee = _employee(db)
    period = _month_end(YEAR, 4)
    _join(employee, date(YEAR, 1, 1))

    outcome = accrue_month(
        db, employee.job_code, period, as_of=date(YEAR, 4, period.day - 1)
    )

    assert outcome.status == "skipped"
    assert outcome.reason == "month has not ended"
    assert _buckets(db, employee.job_code) == []


def test_invalid_employee_year_and_period_are_rejected(db):
    _policy(db)
    employee = _employee(db)
    _join(employee, date(YEAR, 6, 1))
    inactive = _employee(db, deleted=None)

    with pytest.raises(AccrualReferenceError, match="does not exist") as missing:
        allocate_upfront(db, uuid.uuid4(), YEAR, "CL")
    with pytest.raises(AccrualError, match="not active"):
        allocate_upfront(db, inactive.job_code, YEAR, "CL")
    with pytest.raises(AccrualError, match="leave_year"):
        allocate_upfront(db, employee.job_code, 1999, "CL")
    with pytest.raises(AccrualError, match="job_code"):
        allocate_upfront(db, "not-a-uuid", YEAR, "CL")  # type: ignore[arg-type]
    with pytest.raises(AccrualError, match="last day of the month"):
        accrue_month(db, employee.job_code, date(YEAR, 3, 30), as_of=date(YEAR, 3, 31))
    with pytest.raises(AccrualError, match="must be a date"):
        accrue_month(
            db,
            employee.job_code,
            datetime(YEAR, 3, 31),  # type: ignore[arg-type]
            as_of=date(YEAR, 3, 31),
        )
    with db.no_autoflush:
        employee.last_working_date = date(YEAR, 1, 1)
        with pytest.raises(AccrualError, match="before date_of_joining"):
            accrue_month(
                db,
                employee.job_code,
                _month_end(YEAR, 6),
                as_of=_month_end(YEAR, 6),
            )
        employee.last_working_date = None
    def _refuse_database():
        raise AssertionError("scheduled command opened a database")

    with pytest.raises(AssertionError, match="opened a database"):
        execute_command(
            ["upfront", "--year", str(YEAR)],
            session_factory=_refuse_database,
        )

    assert missing.value.status_code == 404
    assert _buckets(db, employee.job_code) == []
