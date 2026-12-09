"""Per-employee command commits on nucleus_alembic_scratch.

The command opens its own sessions and commits them. These tests seed
rows, prove that a later connection can see them, and delete only the
rows they inserted.
"""

import calendar
import itertools
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import sessionmaker

from models.leave_encashment import nc_leave_accrual_assessment
from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_outbox
from models.leave_policy import nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave import commands
from services.leave.commands import EmployeeBatchError, execute_command
from services.leave.quantities import earned_leave_credit

_CODES = itertools.count(450000)
SEVEN = Decimal("7.0000")
TWO = Decimal("2.0000")
TWENTY_FOUR = Decimal("24.0000")
THIRTY = Decimal("30.0000")


def _previous_month_end(today: date) -> date:
    if today.month == 1:
        year, month = today.year - 1, 12
    else:
        year, month = today.year, today.month - 1
    return date(year, month, calendar.monthrange(year, month)[1])


def _require_scratch(session) -> None:
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        pytest.fail(
            f"Refusing database {current!r}.",
            pytrace=False,
        )


def _maker(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _prepare(engine) -> None:
    with engine.begin() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(f"Refusing database {current!r}.", pytrace=False)
        nc_leave_outbox.__table__.create(connection, checkfirst=True)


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


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Command",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    return employee


def _policy(session, year: int) -> nc_leave_policy:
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
        ("EL", TWENTY_FOUR, "monthly", "month_end", True, THIRTY, 3),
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


def _seed(engine, year: int, count: int) -> dict:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        policy = _policy(session, year)
        employees = []
        for _ in range(count):
            employee = _employee(session)
            employee.date_of_joining = date(year, 1, 1)
            employees.append(employee)
        identity = {
            "policy_id": policy.leave_policy_id,
            "job_codes": tuple(employee.job_code for employee in employees),
            "user_ids": tuple(employee.user_id for employee in employees),
        }
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _ordered(engine, seeded: set) -> list:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        return [
            employee.job_code
            for employee in commands._active_employees(session)
            if employee.job_code in seeded
        ]
    finally:
        session.rollback()
        session.close()


def _limit(original, seeded: set):
    def listed(session):
        return [row for row in original(session) if row.job_code in seeded]

    return listed


@dataclass(frozen=True)
class _Bucket:
    leave_balance_bucket_id: uuid.UUID
    type_code: str
    source: str
    original_quantity: Decimal
    expired_quantity: Decimal
    accrual_period: date
    expiry_processed_at: datetime | None


def _buckets(engine, job_code) -> list[_Bucket]:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        rows = list(
            session.scalars(
                select(nc_leave_balance_bucket)
                .where(nc_leave_balance_bucket.job_code == job_code)
                .order_by(
                    nc_leave_balance_bucket.type_code,
                    nc_leave_balance_bucket.credit_date,
                )
            ).all()
        )
        return [
            _Bucket(
                leave_balance_bucket_id=row.leave_balance_bucket_id,
                type_code=row.type_code,
                source=row.source,
                original_quantity=row.original_quantity,
                expired_quantity=row.expired_quantity,
                accrual_period=row.accrual_period,
                expiry_processed_at=row.expiry_processed_at,
            )
            for row in rows
        ]
    finally:
        session.rollback()
        session.close()


def _credited(engine, job_code) -> Decimal:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        row = session.scalars(
            select(nc_leave_balance).where(
                nc_leave_balance.job_code == job_code,
                nc_leave_balance.type_code == "EL",
            )
        ).one_or_none()
        if row is None:
            return Decimal("0.0000")
        return row.credited_quantity
    finally:
        session.rollback()
        session.close()


def _employment(engine, job_code, joining: date | None, last_working: date | None = None) -> None:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        employee = session.get(nc_EmployeeDetails, job_code)
        employee.date_of_joining = joining
        employee.last_working_date = last_working
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _entry_count(engine, job_code, entry_type: str) -> int:
    session = _maker(engine)()
    try:
        return len(
            session.scalars(
                select(nc_leave_transaction).where(
                    nc_leave_transaction.job_code == job_code,
                    nc_leave_transaction.entry_type == entry_type,
                )
            ).all()
        )
    finally:
        session.rollback()
        session.close()


def _delete(engine, identity: dict) -> None:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        for job_code in identity["job_codes"]:
            session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.job_code == job_code))
            session.execute(
                delete(nc_leave_transaction).where(nc_leave_transaction.job_code == job_code)
            )
            # Accrual decisions reference the buckets they credited (migration 20261210_33).
            session.execute(delete(nc_leave_accrual_assessment).where(nc_leave_accrual_assessment.job_code == job_code))
            session.execute(
                delete(nc_leave_balance_bucket).where(
                    nc_leave_balance_bucket.job_code == job_code,
                    nc_leave_balance_bucket.source_bucket_id.is_not(None),
                )
            )
            session.execute(
                delete(nc_leave_balance_bucket).where(
                    nc_leave_balance_bucket.job_code == job_code
                )
            )
            session.execute(delete(nc_leave_balance).where(nc_leave_balance.job_code == job_code))
            session.execute(delete(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == job_code))
        session.execute(
            delete(nc_leave_type).where(nc_leave_type.leave_policy_id == identity["policy_id"])
        )
        session.execute(
            delete(nc_leave_policy).where(nc_leave_policy.leave_policy_id == identity["policy_id"])
        )
        session.execute(delete(nc_user).where(nc_user.user_id.in_(identity["user_ids"])))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def test_upfront_command_does_not_allocate_casual_or_sick(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    year = _previous_month_end(date.today()).year
    identity = _seed(postgres_engine, year, 3)
    try:
        seeded = set(identity["job_codes"])
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        factory = _maker(postgres_engine)
        assert execute_command(["upfront", "--year", str(year)], session_factory=factory) == (
            f"upfront {year}"
        )
        assert execute_command(["upfront", "--year", str(year)], session_factory=factory) == (
            f"upfront {year}"
        )
        for job_code in seeded:
            assert _buckets(postgres_engine, job_code) == []
            assert _entry_count(postgres_engine, job_code, "upfront_credit") == 0
            assert _entry_count(postgres_engine, job_code, "monthly_accrual") == 0
    finally:
        _delete(postgres_engine, identity)


def test_accrual_commits_employees_independently_and_retries(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    period = _previous_month_end(date.today())
    identity = _seed(postgres_engine, period.year, 3)
    try:
        seeded = set(identity["job_codes"])
        ordered = _ordered(postgres_engine, seeded)
        assert len(ordered) == 3
        failing = ordered[0]
        successful = ordered[1:]
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        real_accrue = commands.accrue_month
        state = {"fail": True}
        credit = earned_leave_credit(period.month)

        def accrue(session, job_code, accrual_period, *, as_of):
            outcome = real_accrue(session, job_code, accrual_period, as_of=as_of)
            if state["fail"] and job_code == failing:
                raise RuntimeError("forced employee failure")
            return outcome

        monkeypatch.setattr(commands, "accrue_month", accrue)
        factory = _maker(postgres_engine)
        with pytest.raises(EmployeeBatchError) as caught:
            execute_command(
                ["accrue", "--period", period.isoformat()],
                session_factory=factory,
            )
        assert [item.job_code for item in caught.value.failures] == [failing]
        assert "Command" not in str(caught.value)

        for job_code in successful:
            buckets = _buckets(postgres_engine, job_code)
            assert [bucket.type_code for bucket in buckets] == ["EL"]
            assert buckets[0].original_quantity == credit
            assert buckets[0].accrual_period == period
            assert _entry_count(postgres_engine, job_code, "monthly_accrual") == 1
        assert _buckets(postgres_engine, failing) == []
        assert _entry_count(postgres_engine, failing, "monthly_accrual") == 0

        kept = {
            job_code: _buckets(postgres_engine, job_code)[0].leave_balance_bucket_id
            for job_code in successful
        }
        state["fail"] = False
        assert execute_command(
            ["accrue", "--period", period.isoformat()],
            session_factory=factory,
        ) == f"accrue {period.isoformat()}"

        for job_code in successful:
            assert _buckets(postgres_engine, job_code)[0].leave_balance_bucket_id == kept[job_code]
            assert _entry_count(postgres_engine, job_code, "monthly_accrual") == 1
        retried = _buckets(postgres_engine, failing)
        assert len(retried) == 1
        assert retried[0].original_quantity == credit
        assert _entry_count(postgres_engine, failing, "monthly_accrual") == 1
    finally:
        _delete(postgres_engine, identity)


def test_year_end_commits_employees_independently_and_retries(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    period = _previous_month_end(date.today())
    year = period.year
    identity = _seed(postgres_engine, year, 3)
    try:
        seeded = set(identity["job_codes"])
        ordered = _ordered(postgres_engine, seeded)
        assert len(ordered) == 3
        failing = ordered[-1]
        earlier = ordered[:-1]
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        factory = _maker(postgres_engine)
        assert execute_command(["upfront", "--year", str(year)], session_factory=factory) == (
            f"upfront {year}"
        )
        assert execute_command(
            ["accrue", "--period", period.isoformat()],
            session_factory=factory,
        ) == f"accrue {period.isoformat()}"

        real_close = commands.process_year_end
        state = {"fail": True}

        def close(session, *, job_code, type_code, leave_year):
            if state["fail"] and job_code == failing and type_code == "EL":
                raise RuntimeError("forced employee failure")
            return real_close(
                session,
                job_code=job_code,
                type_code=type_code,
                leave_year=leave_year,
            )

        monkeypatch.setattr(commands, "process_year_end", close)
        with pytest.raises(EmployeeBatchError) as caught:
            execute_command(["year-end", "--year", str(year)], session_factory=factory)
        assert [item.job_code for item in caught.value.failures] == [failing]
        assert "Command" not in str(caught.value)

        for job_code in earlier:
            buckets = _buckets(postgres_engine, job_code)
            by_type = {bucket.type_code: bucket for bucket in buckets if bucket.source != "carry_forward"}
            assert set(by_type) == {"EL"}
            assert by_type["EL"].expiry_processed_at is not None
            assert any(bucket.source == "carry_forward" for bucket in buckets)
            assert _entry_count(postgres_engine, job_code, "expiry") == 0
            assert _entry_count(postgres_engine, job_code, "carry_forward_out") == 1
        failed_buckets = _buckets(postgres_engine, failing)
        assert failed_buckets
        assert all(bucket.expiry_processed_at is None for bucket in failed_buckets)
        assert all(bucket.expired_quantity == Decimal("0.0000") for bucket in failed_buckets)
        assert all(bucket.source != "carry_forward" for bucket in failed_buckets)
        assert _entry_count(postgres_engine, failing, "expiry") == 0
        assert _entry_count(postgres_engine, failing, "carry_forward_out") == 0

        kept_expiry = {
            job_code: _entry_count(postgres_engine, job_code, "expiry") for job_code in earlier
        }
        state["fail"] = False
        assert execute_command(["year-end", "--year", str(year)], session_factory=factory) == (
            f"year-end {year}"
        )

        for job_code in earlier:
            assert _entry_count(postgres_engine, job_code, "expiry") == kept_expiry[job_code]
            assert _entry_count(postgres_engine, job_code, "carry_forward_out") == 1
        closed = _buckets(postgres_engine, failing)
        by_type = {bucket.type_code: bucket for bucket in closed if bucket.source != "carry_forward"}
        assert set(by_type) == {"EL"}
        assert by_type["EL"].expiry_processed_at is not None
        assert any(bucket.source == "carry_forward" for bucket in closed)
        assert _entry_count(postgres_engine, failing, "expiry") == 0
        assert _entry_count(postgres_engine, failing, "carry_forward_out") == 1
    finally:
        _delete(postgres_engine, identity)


def test_accrue_due_catches_up_missed_months_without_repeating(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine, 2026, 2)
    try:
        seeded = set(identity["job_codes"])
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        factory = _maker(postgres_engine)
        assert execute_command(
            ["accrue", "--period", "2026-02-28"],
            session_factory=factory,
        ) == "accrue 2026-02-28"
        kept = {
            job_code: _buckets(postgres_engine, job_code)[0].leave_balance_bucket_id
            for job_code in seeded
        }
        expected = (
            date(2026, 1, 31),
            date(2026, 2, 28),
            date(2026, 3, 31),
            date(2026, 4, 30),
        )
        assert execute_command(
            ["accrue-due", "--as-of", "2026-05-01"],
            session_factory=factory,
        ) == "accrue-due 2026-01-31..2026-04-30"
        assert execute_command(
            ["accrue-due", "--as-of", "2026-05-20"],
            session_factory=factory,
        ) == "accrue-due 2026-01-31..2026-04-30"

        for job_code in seeded:
            buckets = _buckets(postgres_engine, job_code)
            assert tuple(bucket.accrual_period for bucket in buckets) == expected
            assert all(bucket.type_code == "EL" and bucket.original_quantity == TWO for bucket in buckets)
            february = next(
                bucket for bucket in buckets if bucket.accrual_period == date(2026, 2, 28)
            )
            assert february.leave_balance_bucket_id == kept[job_code]
            assert _entry_count(postgres_engine, job_code, "monthly_accrual") == 4
            assert _credited(postgres_engine, job_code) == Decimal("8.0000")
    finally:
        _delete(postgres_engine, identity)


def test_accrue_due_follows_joining_and_last_working_dates(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine, 2026, 3)
    try:
        seeded = set(identity["job_codes"])
        ordered = _ordered(postgres_engine, seeded)
        joined, left, missing = ordered
        _employment(postgres_engine, joined, date(2026, 3, 15))
        _employment(postgres_engine, left, date(2026, 1, 1), date(2026, 2, 10))
        _employment(postgres_engine, missing, None)
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        assert execute_command(
            ["accrue-due", "--as-of", "2026-05-01"],
            session_factory=_maker(postgres_engine),
        ) == "accrue-due 2026-01-31..2026-04-30"

        joined_buckets = _buckets(postgres_engine, joined)
        assert [bucket.accrual_period for bucket in joined_buckets] == [
            date(2026, 3, 31),
            date(2026, 4, 30),
        ]
        assert _credited(postgres_engine, joined) == Decimal("4.0000")
        left_buckets = _buckets(postgres_engine, left)
        assert [bucket.accrual_period for bucket in left_buckets] == [date(2026, 1, 31)]
        assert left_buckets[0].original_quantity == TWO
        assert _credited(postgres_engine, left) == TWO
        assert _buckets(postgres_engine, missing) == []
        assert _credited(postgres_engine, missing) == Decimal("0.0000")
        assert _entry_count(postgres_engine, missing, "monthly_accrual") == 0
    finally:
        _delete(postgres_engine, identity)


def test_accrue_due_retries_a_failed_employee_without_duplicating(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine, 2026, 2)
    try:
        seeded = set(identity["job_codes"])
        ordered = _ordered(postgres_engine, seeded)
        failing, other = ordered
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        factory = _maker(postgres_engine)
        assert execute_command(
            ["accrue", "--period", "2026-01-31"],
            session_factory=factory,
        ) == "accrue 2026-01-31"
        january_id = _buckets(postgres_engine, failing)[0].leave_balance_bucket_id
        real_accrue = commands.accrue_month
        state = {"fail": True}

        def accrue(session, job_code, accrual_period, *, as_of):
            outcome = real_accrue(session, job_code, accrual_period, as_of=as_of)
            if state["fail"] and job_code == failing and accrual_period == date(2026, 2, 28):
                raise RuntimeError("forced month failure")
            return outcome

        monkeypatch.setattr(commands, "accrue_month", accrue)
        with pytest.raises(EmployeeBatchError) as caught:
            execute_command(["accrue-due", "--as-of", "2026-05-01"], session_factory=factory)
        assert [item.job_code for item in caught.value.failures] == [failing]

        failed_buckets = _buckets(postgres_engine, failing)
        assert [bucket.accrual_period for bucket in failed_buckets] == [date(2026, 1, 31)]
        assert failed_buckets[0].leave_balance_bucket_id == january_id
        assert failed_buckets[0].original_quantity == TWO
        assert _credited(postgres_engine, failing) == TWO
        assert _entry_count(postgres_engine, failing, "monthly_accrual") == 1
        other_ids = tuple(
            bucket.leave_balance_bucket_id for bucket in _buckets(postgres_engine, other)
        )
        assert len(other_ids) == 4
        assert _credited(postgres_engine, other) == Decimal("8.0000")

        state["fail"] = False
        assert execute_command(
            ["accrue-due", "--as-of", "2026-05-01"],
            session_factory=factory,
        ) == "accrue-due 2026-01-31..2026-04-30"
        retried = _buckets(postgres_engine, failing)
        assert retried[0].leave_balance_bucket_id == january_id
        assert [bucket.accrual_period for bucket in retried] == [
            date(2026, 1, 31),
            date(2026, 2, 28),
            date(2026, 3, 31),
            date(2026, 4, 30),
        ]
        assert _entry_count(postgres_engine, failing, "monthly_accrual") == 4
        assert _credited(postgres_engine, failing) == Decimal("8.0000")
        assert tuple(
            bucket.leave_balance_bucket_id for bucket in _buckets(postgres_engine, other)
        ) == other_ids
        assert _entry_count(postgres_engine, other, "monthly_accrual") == 4
    finally:
        _delete(postgres_engine, identity)


def test_accrue_due_concurrent_runs_credit_each_month_once(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine, 2026, 1)
    try:
        seeded = set(identity["job_codes"])
        job_code = identity["job_codes"][0]
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                barrier.wait(timeout=10)
                execute_command(
                    ["accrue-due", "--as-of", "2026-04-01"],
                    session_factory=_maker(postgres_engine),
                )
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)

        assert all(not thread.is_alive() for thread in threads)
        assert errors == []
        buckets = _buckets(postgres_engine, job_code)
        assert [bucket.accrual_period for bucket in buckets] == [
            date(2026, 1, 31),
            date(2026, 2, 28),
            date(2026, 3, 31),
        ]
        assert all(bucket.original_quantity == TWO for bucket in buckets)
        assert _entry_count(postgres_engine, job_code, "monthly_accrual") == 3
        assert _credited(postgres_engine, job_code) == Decimal("6.0000")
    finally:
        _delete(postgres_engine, identity)
