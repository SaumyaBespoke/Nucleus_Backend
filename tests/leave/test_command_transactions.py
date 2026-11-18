"""Per-employee command commits on nucleus_alembic_scratch.

The command opens its own sessions and commits them. These tests seed
rows, prove that a later connection can see them, and delete only the
rows they inserted.
"""

import calendar
import itertools
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import sessionmaker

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
SIXTEEN = Decimal("16.0000")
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


def test_upfront_commits_employees_independently_and_retries(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    year = _previous_month_end(date.today()).year
    identity = _seed(postgres_engine, year, 3)
    try:
        seeded = set(identity["job_codes"])
        ordered = _ordered(postgres_engine, seeded)
        assert set(ordered) == seeded
        assert len(ordered) == 3
        failing = ordered[1]
        successful = [ordered[0], ordered[2]]
        original = commands._active_employees
        monkeypatch.setattr(commands, "_active_employees", _limit(original, seeded))
        real_allocate = commands.allocate_upfront
        state = {"fail": True}

        def allocate(session, job_code, leave_year, type_code):
            outcome = real_allocate(session, job_code, leave_year, type_code)
            if state["fail"] and job_code == failing and type_code == "SL":
                raise RuntimeError("forced employee failure")
            return outcome

        monkeypatch.setattr(commands, "allocate_upfront", allocate)
        factory = _maker(postgres_engine)
        with pytest.raises(EmployeeBatchError) as caught:
            execute_command(["upfront", "--year", str(year)], session_factory=factory)
        assert [item.job_code for item in caught.value.failures] == [failing]
        assert "Command" not in str(caught.value)

        for job_code in successful:
            buckets = _buckets(postgres_engine, job_code)
            assert sorted(bucket.type_code for bucket in buckets) == ["CL", "SL"]
            assert {bucket.original_quantity for bucket in buckets} == {SEVEN}
            assert _entry_count(postgres_engine, job_code, "upfront_credit") == 2
        assert _buckets(postgres_engine, failing) == []
        assert _entry_count(postgres_engine, failing, "upfront_credit") == 0

        kept = {
            job_code: {bucket.leave_balance_bucket_id for bucket in _buckets(postgres_engine, job_code)}
            for job_code in successful
        }
        state["fail"] = False
        assert execute_command(["upfront", "--year", str(year)], session_factory=factory) == (
            f"upfront {year}"
        )

        for job_code in successful:
            assert {
                bucket.leave_balance_bucket_id for bucket in _buckets(postgres_engine, job_code)
            } == kept[job_code]
            assert _entry_count(postgres_engine, job_code, "upfront_credit") == 2
        retried = _buckets(postgres_engine, failing)
        assert sorted(bucket.type_code for bucket in retried) == ["CL", "SL"]
        assert {bucket.original_quantity for bucket in retried} == {SEVEN}
        assert _entry_count(postgres_engine, failing, "upfront_credit") == 2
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
            assert by_type["CL"].expired_quantity == SEVEN
            assert by_type["SL"].expired_quantity == SEVEN
            assert by_type["CL"].expiry_processed_at is not None
            assert by_type["SL"].expiry_processed_at is not None
            assert by_type["EL"].expiry_processed_at is not None
            assert any(bucket.source == "carry_forward" for bucket in buckets)
            assert _entry_count(postgres_engine, job_code, "expiry") == 2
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
        assert by_type["CL"].expiry_processed_at is not None
        assert by_type["EL"].expiry_processed_at is not None
        assert any(bucket.source == "carry_forward" for bucket in closed)
        assert _entry_count(postgres_engine, failing, "expiry") == 2
        assert _entry_count(postgres_engine, failing, "carry_forward_out") == 1
    finally:
        _delete(postgres_engine, identity)
