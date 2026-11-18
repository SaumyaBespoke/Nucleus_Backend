"""HR balance adjustments on nucleus_alembic_scratch.

Every test checks ``current_database()`` before writing and rolls back
through ``postgres_db``.
"""

import itertools
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_transaction
from models.leave_notification import nc_leave_hr_reviewer, nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.user import nc_user
from services.leave.accrual_service import allocate_upfront
from services.leave.adjustment_service import (
    AdjustmentError,
    AdjustmentForbidden,
    adjust_balance,
)
from services.leave.policy_service import deactivate_hr_reviewer
from services.leave.balance_service import validate_balance
from services.leave.request_service import submit_request

_CODES = itertools.count(270000)
ZERO = Decimal("0.0000")
ONE = Decimal("1.0000")
ONE_HALF = Decimal("1.5000")
SIX = Decimal("6.0000")
SIX_HALF = Decimal("6.5000")
SEVEN = Decimal("7.0000")
EIGHT = Decimal("8.0000")
SIXTEEN = Decimal("16.0000")
THIRTY = Decimal("30.0000")
YEAR = 2026
MONDAY = date(2026, 3, 2)
CREDIT_ON = date(2026, 6, 15)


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
    for name in (
        "nc_leave_outbox",
        "nc_notification",
        "nc_leave_hr_reviewer",
        "nc_company_holiday",
    ):
        schemas = postgres_db.execute(
            text(
                "SELECT n.nspname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = :name"
            ),
            {"name": name},
        ).scalars().all()
        assert schemas == ["leave_ledger_it"]
    return postgres_db


def _user(session) -> nc_user:
    user = nc_user(user_code=next(_CODES), accessLevel=1, status=1, deleted=False)
    session.add(user)
    session.flush()
    return user


def _reviewer(session) -> nc_user:
    user = _user(session)
    session.add(nc_leave_hr_reviewer(user_id=user.user_id, is_active=True))
    session.flush()
    return user


def _employee(session) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Adjust",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    employee.date_of_joining = date(YEAR, 1, 1)
    return employee


def _policy(session) -> nc_leave_policy:
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(YEAR, 1, 1),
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


def _office(session):
    _policy(session)
    return _reviewer(session), _employee(session)


def _balance(session, job_code, type_code: str) -> nc_leave_balance:
    balance = session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == YEAR,
        )
    ).one()
    session.refresh(balance)
    return balance


def _adjust(session, actor, employee, **overrides):
    values = {
        "actor_user_id": actor.user_id,
        "job_code": employee.job_code,
        "type_code": "CL",
        "leave_year": YEAR,
        "quantity": ONE_HALF,
        "reason": "verified attendance correction",
        "token": f"token-{next(_CODES)}",
        "credit_date": CREDIT_ON,
    }
    values.update(overrides)
    return adjust_balance(session, **values)


def test_positive_adjustment_posts_bucket_snapshot_and_ledger(db):
    actor, employee = _office(db)
    calls = _guard(db)
    result = _adjust(db, actor, employee)
    assert calls == []

    balance = _balance(db, employee.job_code, "CL")
    bucket = db.get(nc_leave_balance_bucket, result.leave_balance_bucket_id)
    ledger = db.get(nc_leave_transaction, result.leave_transaction_id)
    assert result.status == "posted"
    assert result.quantity == ONE_HALF
    assert bucket.source == "hr_adjustment"
    assert bucket.credit_date == CREDIT_ON
    assert bucket.original_quantity == ONE_HALF
    assert bucket.reserved_quantity == ZERO
    assert bucket.used_quantity == ZERO
    assert bucket.written_off_quantity == ZERO
    assert bucket.idempotency_key == f"hr-adjustment:{ledger.idempotency_key.removeprefix('hr-adjustment:')}"
    assert ledger.entry_type == "hr_adjustment"
    assert ledger.idempotency_key == bucket.idempotency_key
    assert ledger.credited_delta == ONE_HALF
    assert ledger.written_off_delta == ZERO
    assert ledger.actor_kind == "hr"
    assert ledger.actor_user_id == actor.user_id
    assert ledger.reason == "verified attendance correction"
    assert balance.credited_quantity == ONE_HALF
    assert balance.available_quantity == ONE_HALF
    assert balance.reserved_quantity == ZERO
    assert balance.written_off_quantity == ZERO
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_outbox)
            .where(nc_leave_outbox.job_code == employee.job_code)
        )
        == 0
    )
    validate_balance(db, balance)


def test_negative_adjustment_writes_off_available_quantity(db):
    actor, employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    bucket = db.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.job_code == employee.job_code
        )
    ).one()
    first = _adjust(
        db,
        actor,
        employee,
        quantity=-ONE_HALF,
        token="write-off-once",
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        credit_date=None,
    )
    second = _adjust(
        db,
        actor,
        employee,
        quantity=-ONE_HALF,
        token="write-off-once",
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        credit_date=None,
    )

    db.refresh(bucket)
    balance = _balance(db, employee.job_code, "CL")
    assert first.status == "posted"
    assert second.status == "replayed"
    assert first.leave_transaction_id == second.leave_transaction_id
    assert bucket.original_quantity == SEVEN
    assert bucket.written_off_quantity == ONE_HALF
    assert bucket.reserved_quantity == ZERO
    assert bucket.used_quantity == ZERO
    assert bucket.available_quantity == Decimal("5.5000")
    assert balance.credited_quantity == SEVEN
    assert balance.written_off_quantity == ONE_HALF
    assert balance.available_quantity == Decimal("5.5000")
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_transaction)
            .where(nc_leave_transaction.idempotency_key == "hr-adjustment:write-off-once")
        )
        == 1
    )
    validate_balance(db, balance)


def test_negative_adjustment_refuses_to_consume_reserved_quantity(db):
    actor, employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    submit_request(
        db,
        member_id=employee.user_id,
        type_code="CL",
        start_date=MONDAY,
        end_date=MONDAY,
        portion="full",
        submitted_at=datetime(YEAR, 3, 2, 9, 0, tzinfo=timezone.utc),
    )
    bucket = db.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.job_code == employee.job_code,
            nc_leave_balance_bucket.source == "upfront",
        )
    ).one()
    before_reserved = bucket.reserved_quantity
    before_used = bucket.used_quantity
    with pytest.raises(AdjustmentError, match="reserved quantity"):
        _adjust(
            db,
            actor,
            employee,
            quantity=-SIX_HALF,
            token="touches-reserved",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            credit_date=None,
        )

    db.refresh(bucket)
    balance = _balance(db, employee.job_code, "CL")
    assert before_reserved == ONE
    assert bucket.reserved_quantity == ONE
    assert bucket.used_quantity == before_used == ZERO
    assert bucket.written_off_quantity == ZERO
    assert balance.reserved_quantity == ONE
    assert balance.written_off_quantity == ZERO
    assert balance.available_quantity == SIX
    assert _adjustment_count(db, "touches-reserved") == 0
    validate_balance(db, balance)


def test_negative_adjustment_cannot_reduce_available_quantity_below_zero(db):
    actor, employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    bucket = db.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.job_code == employee.job_code
        )
    ).one()
    with pytest.raises(AdjustmentError, match="below zero"):
        _adjust(
            db,
            actor,
            employee,
            quantity=-EIGHT,
            token="below-zero",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            credit_date=None,
        )

    db.refresh(bucket)
    balance = _balance(db, employee.job_code, "CL")
    assert bucket.written_off_quantity == ZERO
    assert bucket.available_quantity == SEVEN
    assert balance.available_quantity == SEVEN
    assert balance.written_off_quantity == ZERO
    assert _adjustment_count(db, "below-zero") == 0
    validate_balance(db, balance)


def test_duplicate_positive_token_does_not_double_post(db):
    actor, employee = _office(db)
    first = _adjust(db, actor, employee, token="same-credit", quantity=ONE)
    second = _adjust(db, actor, employee, token="same-credit", quantity=ONE)

    balance = _balance(db, employee.job_code, "CL")
    assert first.status == "posted"
    assert second.status == "replayed"
    assert first.leave_balance_bucket_id == second.leave_balance_bucket_id
    assert first.leave_transaction_id == second.leave_transaction_id
    assert balance.credited_quantity == ONE
    assert balance.available_quantity == ONE
    assert _adjustment_count(db, "same-credit") == 1
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_balance_bucket)
            .where(nc_leave_balance_bucket.job_code == employee.job_code)
        )
        == 1
    )
    validate_balance(db, balance)


def test_non_reviewer_cannot_adjust_a_balance(db):
    _reviewer, employee = _office(db)
    outsider = _user(db)
    outsider.accessLevel = 3
    db.flush()
    with pytest.raises(AdjustmentForbidden, match="active HR reviewer"):
        _adjust(db, outsider, employee, token="outsider-credit")

    assert outsider.accessLevel == 3
    assert _adjustment_count(db, "outsider-credit") == 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_balance)
            .where(nc_leave_balance.job_code == employee.job_code)
        )
        == 0
    )


def test_deactivated_reviewer_cannot_adjust_after_the_lock(postgres_engine):
    with postgres_engine.begin() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == (
            "nucleus_alembic_scratch"
        )
        for model in (nc_leave_hr_reviewer, nc_leave_outbox):
            model.__table__.create(connection, checkfirst=True)
    identity = _seed_adjustment_pair(postgres_engine)
    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    caught: list[BaseException] = []

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            deactivate_hr_reviewer(
                session,
                actor_user_id=identity["actor_id"],
                user_id=identity["other_id"],
            )
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding deactivation was not released")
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
            errors.append(TimeoutError("the holding deactivation did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        waiter_starting.set()
        try:
            adjust_balance(
                session,
                actor_user_id=identity["other_id"],
                job_code=identity["job_code"],
                type_code="CL",
                leave_year=YEAR,
                quantity=ONE,
                reason="stale authorization",
                token="stale-adjustment",
                credit_date=CREDIT_ON,
            )
            session.commit()
            errors.append(AssertionError("the deactivated reviewer posted an adjustment"))
        except AdjustmentForbidden as exc:
            caught.append(exc)
            session.rollback()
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
        lock_row = _await_reviewer_lock(postgres_engine)
        assert lock_row[1] == "Lock"
        assert lock_row[2] == "transactionid"
        assert lock_row[5] == "nc_leave_hr_reviewer"
        release_holder.set()
        holder.join(20)
        waiter.join(20)
        assert errors == []
        assert len(caught) == 1
        session, connection = _connected(postgres_engine)
        try:
            assert _adjustment_count(session, "stale-adjustment") == 0
            other = session.get(nc_leave_hr_reviewer, identity["other_id"])
            assert other.is_active is False
        finally:
            session.close()
            connection.close()
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_adjustment_pair(postgres_engine, identity)


def test_failed_adjustment_leaves_no_partial_records(db):
    actor, employee = _office(db)
    allocate_upfront(db, employee.job_code, YEAR, "CL")
    bucket = db.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.job_code == employee.job_code
        )
    ).one()
    buckets_before = db.scalar(
        select(func.count())
        .select_from(nc_leave_balance_bucket)
        .where(nc_leave_balance_bucket.job_code == employee.job_code)
    )
    movements_before = db.scalar(
        select(func.count())
        .select_from(nc_leave_transaction)
        .where(nc_leave_transaction.job_code == employee.job_code)
    )
    with pytest.raises(AdjustmentError, match="below zero"):
        _adjust(
            db,
            actor,
            employee,
            quantity=-EIGHT,
            token="rolled-back",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            credit_date=None,
        )

    db.refresh(bucket)
    balance = _balance(db, employee.job_code, "CL")
    assert bucket.written_off_quantity == ZERO
    assert balance.credited_quantity == SEVEN
    assert balance.available_quantity == SEVEN
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_balance_bucket)
            .where(nc_leave_balance_bucket.job_code == employee.job_code)
        )
        == buckets_before
    )
    assert (
        db.scalar(
            select(func.count())
            .select_from(nc_leave_transaction)
            .where(nc_leave_transaction.job_code == employee.job_code)
        )
        == movements_before
    )
    assert _adjustment_count(db, "rolled-back") == 0


def _adjustment_count(session, token: str) -> int:
    return session.scalar(
        select(func.count())
        .select_from(nc_leave_transaction)
        .where(nc_leave_transaction.idempotency_key == f"hr-adjustment:{token}")
    )


def _guard(session) -> list[str]:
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
    return calls


def _connected(engine) -> tuple[Session, object]:
    connection = engine.connect()
    session = Session(bind=connection)
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        session.close()
        connection.close()
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)
    return session, connection


def _await_reviewer_lock(engine) -> tuple:
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(f"Refusing database {current!r}.", pytrace=False)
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
                      AND relation.relname = 'nc_leave_hr_reviewer'
                      AND blocked.query LIKE 'SELECT leave_ledger_it.nc_leave_hr_reviewer.%'
                    """
                )
            ).all()
            if rows:
                return rows[0]
            time.sleep(0.02)
        pytest.fail(
            "adjustment did not wait on the open nc_leave_hr_reviewer row lock",
            pytrace=False,
        )
    finally:
        connection.close()


def _seed_adjustment_pair(engine) -> dict:
    session, connection = _connected(engine)
    try:
        actor = _user(session)
        other = _user(session)
        session.add(nc_leave_hr_reviewer(user_id=actor.user_id, is_active=True))
        session.add(nc_leave_hr_reviewer(user_id=other.user_id, is_active=True))
        policy = _policy(session)
        employee = _employee(session)
        session.commit()
        return {
            "actor_id": actor.user_id,
            "other_id": other.user_id,
            "employee_user_id": employee.user_id,
            "job_code": employee.job_code,
            "policy_id": policy.leave_policy_id,
        }
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_adjustment_pair(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        job = identity["job_code"]
        session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.job_code == job))
        session.execute(
            delete(nc_leave_transaction).where(nc_leave_transaction.job_code == job)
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
        ids = (
            identity["actor_id"],
            identity["other_id"],
            identity["employee_user_id"],
        )
        session.execute(
            delete(nc_leave_hr_reviewer).where(nc_leave_hr_reviewer.user_id.in_(ids))
        )
        session.execute(delete(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == job))
        session.execute(delete(nc_user).where(nc_user.user_id.in_(ids)))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()
