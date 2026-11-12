"""FIFO reservation and balance reads.

SQLite covers the service rules. PostgreSQL tests use ``postgres_db`` and
therefore ``TEST_DATABASE_URL`` only, on ``nucleus_alembic_scratch``.
"""

import itertools
import uuid
from datetime import date
from decimal import ROUND_DOWN, Decimal

import pytest
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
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
from models.leave_request import nc_leave_request, nc_leave_request_day
from models.user import nc_user
from services.leave.balance_service import (
    BalanceConsistencyError,
    BalanceError,
    BalanceNotFound,
    BalanceReferenceError,
    InsufficientBalance,
    eligible_buckets,
    get_balance,
    list_balances,
    reserve_request,
    validate_balance,
)
from services.leave.ledger import LedgerPost, post_transaction, reverse_transaction
from services.leave.quantities import SESSION_QUANTITY

_CODES = itertools.count(5000)
ZERO = Decimal("0.0000")
_ENTRY_FOR_SOURCE = {
    "upfront": "upfront_credit",
    "monthly_accrual": "monthly_accrual",
    "carry_forward": "carry_forward_in",
    "hr_adjustment": "hr_adjustment",
}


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


@pytest.fixture(scope="module")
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

    Base.metadata.create_all(
        database,
        tables=[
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
        ],
    )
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


def _count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model))


class Office:
    """One employee, policy, and the rows a balance test inserts."""

    def __init__(self, session: Session):
        self.session = session
        self.user = nc_user(
            user_code=next(_CODES),
            accessLevel=1,
            status=1,
            deleted=False,
        )
        session.add(self.user)
        session.flush()
        self.employee = nc_EmployeeDetails(
            employee_code=next(_CODES),
            user_id=self.user.user_id,
            first_name="Balance",
            deleted=False,
        )
        session.add(self.employee)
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

    def leave_type(
        self,
        code: str,
        *,
        entitlement: str,
        method: str,
        timing: str,
        carry: bool,
        sort_order: int,
        cap: str | None = None,
    ) -> nc_leave_type:
        row = nc_leave_type(
            leave_policy_id=self.policy.leave_policy_id,
            type_code=code,
            display_name=f"{code} leave",
            annual_entitlement=d(entitlement),
            credit_method=method,
            prorate_for_new_joiner=False,
            credit_timing=timing,
            allow_carry_forward=carry,
            carry_forward_cap=None if cap is None else d(cap),
            expires_at_leave_year_end=True,
            is_paid=True,
            sort_order=sort_order,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def snapshot(
        self,
        leave_type: nc_leave_type,
        year: int,
    ) -> nc_leave_balance:
        row = nc_leave_balance(
            job_code=self.employee.job_code,
            leave_type_id=leave_type.leave_type_id,
            type_code=leave_type.type_code,
            leave_year=year,
            credited_quantity=ZERO,
            reserved_quantity=ZERO,
            used_quantity=ZERO,
            expired_quantity=ZERO,
            transferred_quantity=ZERO,
            written_off_quantity=ZERO,
            carried_in_quantity=ZERO,
        )
        self.session.add(row)
        self.session.flush()
        return row

    def bucket(
        self,
        balance: nc_leave_balance,
        *,
        original: str,
        credit_date: date,
        source: str = "monthly_accrual",
        reserved: str = "0.0000",
        bucket_id: uuid.UUID | None = None,
        source_bucket: nc_leave_balance_bucket | None = None,
        source_credit_date: date | None = None,
        applied_cap: str | None = None,
        record_credit: bool = True,
    ) -> nc_leave_balance_bucket:
        amount = d(original)
        held = d(reserved)
        values = {
            "leave_balance_id": balance.leave_balance_id,
            "job_code": balance.job_code,
            "leave_type_id": balance.leave_type_id,
            "type_code": balance.type_code,
            "leave_year": balance.leave_year,
            "source": source,
            "credit_date": credit_date,
            "original_quantity": amount,
            "reserved_quantity": held,
            "idempotency_key": f"bucket-{uuid.uuid4()}",
        }
        if bucket_id is not None:
            values["leave_balance_bucket_id"] = bucket_id
        if source == "carry_forward":
            values["source_bucket_id"] = source_bucket.leave_balance_bucket_id
            values["source_credit_date"] = source_credit_date
            values["applied_cap_quantity"] = d(applied_cap)
        row = nc_leave_balance_bucket(**values)
        self.session.add(row)
        self.session.flush()
        if record_credit:
            actor_kind = "system"
            actor_user_id = None
            reason = None
            if source == "hr_adjustment":
                actor_kind = "hr"
                actor_user_id = self.user.user_id
                reason = "opening credit"
            post_transaction(
                self.session,
                LedgerPost(
                    entry_type=_ENTRY_FOR_SOURCE[source],
                    idempotency_key=f"credit-{uuid.uuid4()}",
                    leave_balance_bucket_id=row.leave_balance_bucket_id,
                    actor_kind=actor_kind,
                    actor_user_id=actor_user_id,
                    reason=reason,
                    credited_delta=amount,
                ),
            )
        balance.reserved_quantity = balance.reserved_quantity + held
        self.session.flush()
        return row

    def request(
        self,
        leave_type: nc_leave_type,
        year: int,
        sessions: list[tuple[date, str]],
    ) -> nc_leave_request:
        start = min(day for day, _session_name in sessions)
        end = max(day for day, _session_name in sessions)
        request = nc_leave_request(
            job_code=self.employee.job_code,
            leave_policy_id=self.policy.leave_policy_id,
            leave_type_id=leave_type.leave_type_id,
            type_code=leave_type.type_code,
            leave_year=year,
            status="pending",
            is_retroactive=False,
            retroactive_window_days=7,
            is_hr_exception=False,
            routed_to="hr",
            submitted_by_user_id=self.user.user_id,
            start_date=start,
            end_date=end,
            total_quantity=SESSION_QUANTITY * len(sessions),
            reservation_cycle=1,
        )
        self.session.add(request)
        self.session.flush()
        for when, session_name in sessions:
            self.session.add(
                nc_leave_request_day(
                    leave_request_code=request.leave_request_code,
                    job_code=self.employee.job_code,
                    leave_date=when,
                    session=session_name,
                    quantity=SESSION_QUANTITY,
                    blocks_calendar=True,
                )
            )
        self.session.flush()
        return request


def _earned(office: Office) -> nc_leave_type:
    return office.leave_type(
        "EL",
        entitlement="16.0000",
        method="monthly",
        timing="month_end",
        carry=True,
        sort_order=3,
        cap="30.0000",
    )


def _movement(
    bucket: nc_leave_balance_bucket, **values
) -> nc_leave_transaction:
    row = nc_leave_transaction(
        job_code=bucket.job_code,
        leave_type_id=bucket.leave_type_id,
        type_code=bucket.type_code,
        leave_year=bucket.leave_year,
        leave_balance_bucket_id=bucket.leave_balance_bucket_id,
        actor_kind=values.pop("actor_kind", "system"),
        idempotency_key=values.pop("idempotency_key", f"row-{uuid.uuid4()}"),
        **values,
    )
    return row


def _post_credit(office: Office, bucket: nc_leave_balance_bucket, entry_type: str):
    return post_transaction(
        office.session,
        LedgerPost(
            entry_type=entry_type,
            idempotency_key=f"{entry_type}-{uuid.uuid4()}",
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=bucket.original_quantity,
        ),
    )


def _reserve(office: Office, request: nc_leave_request):
    return reserve_request(
        office.session,
        leave_request_code=request.leave_request_code,
        actor_kind="employee",
        actor_user_id=office.user.user_id,
    )


def test_reads_one_balance_and_all_types(db):
    office = Office(db)
    earned = _earned(office)
    casual = office.leave_type(
        "CL",
        entitlement="7.0000",
        method="upfront",
        timing="year_start",
        carry=False,
        sort_order=1,
    )
    earned_balance = office.snapshot(earned, 2026)
    casual_balance = office.snapshot(casual, 2026)
    office.bucket(
        earned_balance,
        original="1.3333",
        credit_date=date(2026, 1, 31),
        source="monthly_accrual",
    )
    office.bucket(
        casual_balance,
        original="7.0000",
        credit_date=date(2026, 1, 1),
        source="upfront",
    )

    earned_view = get_balance(
        db,
        job_code=office.employee.job_code,
        type_code="EL",
        leave_year=2026,
    )
    listed = list_balances(
        db, job_code=office.employee.job_code, leave_year=2026
    )

    assert earned_view.display_name == "EL leave"
    assert type(earned_view.credited_quantity) is Decimal
    assert earned_view.credited_quantity == d("1.3333")
    assert earned_view.entitled_quantity == d("16.0000")
    assert earned_view.accrued_quantity == d("1.3333")
    assert earned_view.carried_in_quantity == ZERO
    assert earned_view.available_quantity == d("1.3333")
    assert earned_view.reserved_quantity == ZERO
    assert earned_view.used_quantity == ZERO
    assert earned_view.buckets[0].original_quantity == d("1.3333")
    assert [view.type_code for view in listed] == ["CL", "EL"]
    assert listed[0].accrued_quantity == d("7.0000")
    assert listed[0].entitled_quantity == d("7.0000")


def test_missing_balance_is_an_error_and_an_empty_list(db):
    office = Office(db)
    _earned(office)

    assert (
        list_balances(db, job_code=office.employee.job_code, leave_year=2026)
        == ()
    )
    with pytest.raises(BalanceNotFound, match="does not exist"):
        get_balance(
            db,
            job_code=office.employee.job_code,
            type_code="EL",
            leave_year=2026,
        )
    with pytest.raises(BalanceReferenceError, match="employee does not exist"):
        get_balance(
            db,
            job_code=uuid.uuid4(),
            type_code="EL",
            leave_year=2026,
        )
    with pytest.raises(BalanceError, match="leave year"):
        get_balance(
            db,
            job_code=office.employee.job_code,
            type_code="EL",
            leave_year=1999,
        )
    with pytest.raises(BalanceError, match="leave type"):
        get_balance(
            db,
            job_code=office.employee.job_code,
            type_code="XX",
            leave_year=2026,
        )


def test_inconsistent_snapshot_is_not_repaired(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    office.bucket(
        balance,
        original="1.0000",
        credit_date=date(2026, 1, 31),
    )
    balance.reserved_quantity = d("0.1000")
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="do not match the sum"):
        get_balance(
            db,
            job_code=office.employee.job_code,
            type_code="EL",
            leave_year=2026,
        )

    db.refresh(balance)
    assert balance.reserved_quantity == d("0.1000")
    assert _count(db, nc_leave_transaction) == 1


def test_fifo_uses_credit_date_then_primary_key(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    later = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 31),
        bucket_id=uuid.UUID("00000000-0000-0000-0000-00000000000a"),
    )
    earlier = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 1),
        bucket_id=uuid.UUID("00000000-0000-0000-0000-00000000000b"),
    )
    request = office.request(earned, 2026, [(date(2026, 1, 31), "first_half")])

    allocations = _reserve(office, request)

    assert [row.leave_balance_bucket_id for row in allocations] == [
        earlier.leave_balance_bucket_id
    ]
    db.refresh(earlier)
    db.refresh(later)
    db.refresh(balance)
    assert earlier.reserved_quantity == SESSION_QUANTITY
    assert later.reserved_quantity == ZERO
    assert balance.reserved_quantity == SESSION_QUANTITY
    assert balance.used_quantity == ZERO
    assert balance.available_quantity == d("0.5000")


def test_same_credit_date_breaks_the_tie_by_primary_key_not_source_date(db):
    office = Office(db)
    earned = _earned(office)
    source_balance = office.snapshot(earned, 2025)
    first_source = office.bucket(
        source_balance,
        original="0.5000",
        credit_date=date(2025, 6, 30),
        source="monthly_accrual",
    )
    second_source = office.bucket(
        source_balance,
        original="0.5000",
        credit_date=date(2025, 7, 31),
        source="monthly_accrual",
    )
    balance = office.snapshot(earned, 2026)
    low_id = uuid.UUID("00000000-0000-0000-0000-00000000000a")
    high_id = uuid.UUID("00000000-0000-0000-0000-00000000000b")
    low = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 1),
        source="carry_forward",
        bucket_id=low_id,
        source_bucket=first_source,
        source_credit_date=date(2026, 6, 30),
        applied_cap="30.0000",
    )
    high = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 1),
        source="carry_forward",
        bucket_id=high_id,
        source_bucket=second_source,
        source_credit_date=date(2026, 1, 2),
        applied_cap="30.0000",
    )
    request = office.request(earned, 2026, [(date(2026, 3, 2), "first_half")])

    allocations = _reserve(office, request)

    assert allocations[0].leave_balance_bucket_id == low.leave_balance_bucket_id
    db.refresh(low)
    db.refresh(high)
    assert low.reserved_quantity == SESSION_QUANTITY
    assert high.reserved_quantity == ZERO
    view = get_balance(
        db, job_code=office.employee.job_code, type_code="EL", leave_year=2026
    )
    assert view.carried_in_quantity == d("1.0000")
    assert view.accrued_quantity == ZERO
    assert [bucket.leave_balance_bucket_id for bucket in view.buckets] == [
        low.leave_balance_bucket_id,
        high.leave_balance_bucket_id,
    ]


def test_january_carry_is_consumed_before_the_month_end_bucket(db):
    office = Office(db)
    earned = _earned(office)
    source_balance = office.snapshot(earned, 2025)
    source = office.bucket(
        source_balance,
        original="0.5000",
        credit_date=date(2025, 12, 31),
        source="monthly_accrual",
    )
    balance = office.snapshot(earned, 2026)
    month = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 31),
        bucket_id=uuid.UUID("00000000-0000-0000-0000-00000000000a"),
    )
    carry = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 1),
        source="carry_forward",
        bucket_id=uuid.UUID("00000000-0000-0000-0000-00000000000b"),
        source_bucket=source,
        source_credit_date=date(2026, 6, 30),
        applied_cap="30.0000",
    )
    request = office.request(earned, 2026, [(date(2026, 1, 31), "second_half")])
    chosen = eligible_buckets(
        db,
        job_code=office.employee.job_code,
        type_code="EL",
        leave_year=2026,
        on=date(2026, 1, 31),
    )

    allocations = _reserve(office, request)

    assert [bucket.leave_balance_bucket_id for bucket in chosen] == [
        carry.leave_balance_bucket_id,
        month.leave_balance_bucket_id,
    ]
    assert allocations[0].leave_balance_bucket_id == carry.leave_balance_bucket_id
    db.refresh(month)
    assert month.reserved_quantity == ZERO


def test_session_splits_across_two_buckets(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    first = office.bucket(
        balance,
        original="0.2000",
        credit_date=date(2026, 1, 31),
    )
    second = office.bucket(
        balance,
        original="1.0000",
        credit_date=date(2026, 2, 28),
    )
    request = office.request(earned, 2026, [(date(2026, 3, 2), "first_half")])

    allocations = _reserve(office, request)

    assert [row.quantity for row in allocations] == [d("0.2000"), d("0.3000")]
    assert [row.leave_balance_bucket_id for row in allocations] == [
        first.leave_balance_bucket_id,
        second.leave_balance_bucket_id,
    ]
    db.refresh(balance)
    assert balance.reserved_quantity == SESSION_QUANTITY
    assert balance.used_quantity == ZERO
    assert balance.available_quantity == d("0.7000")
    assert _count(db, nc_leave_transaction) == 4


def test_exhausted_and_future_buckets_are_not_consumed(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    exhausted = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 31),
        reserved="0.5000",
    )
    future = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 3, 31),
    )
    usable = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 2, 28),
    )
    request = office.request(earned, 2026, [(date(2026, 3, 1), "first_half")])
    eligible = eligible_buckets(
        db,
        job_code=office.employee.job_code,
        type_code="EL",
        leave_year=2026,
        on=date(2026, 3, 1),
    )

    allocations = _reserve(office, request)

    assert [bucket.leave_balance_bucket_id for bucket in eligible] == [
        usable.leave_balance_bucket_id
    ]
    assert allocations[0].leave_balance_bucket_id == usable.leave_balance_bucket_id
    db.refresh(exhausted)
    db.refresh(future)
    assert exhausted.reserved_quantity == d("0.5000")
    assert future.reserved_quantity == ZERO


def test_insufficient_balance_leaves_no_allocation(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 31),
    )
    request = office.request(
        earned,
        2026,
        [
            (date(2026, 2, 2), "first_half"),
            (date(2026, 2, 2), "second_half"),
        ],
    )
    commits = {"count": 0}
    rollbacks = {"count": 0}
    commit = db.commit
    rollback = db.rollback

    def _commit(*args, **kwargs):
        commits["count"] += 1
        return commit(*args, **kwargs)

    def _rollback(*args, **kwargs):
        rollbacks["count"] += 1
        return rollback(*args, **kwargs)

    db.commit = _commit
    db.rollback = _rollback
    try:
        with pytest.raises(InsufficientBalance, match="insufficient"):
            _reserve(office, request)
    finally:
        db.commit = commit
        db.rollback = rollback

    assert commits["count"] == 0
    assert rollbacks["count"] == 0
    assert _count(db, nc_leave_allocation) == 0
    posted = db.scalars(select(nc_leave_transaction)).all()
    assert [row.entry_type for row in posted] == ["monthly_accrual"]
    db.refresh(balance)
    assert balance.reserved_quantity == ZERO
    assert db.get(nc_EmployeeDetails, office.employee.job_code) is not None


def test_replay_does_not_double_post(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    office.bucket(
        balance,
        original="1.0000",
        credit_date=date(2026, 1, 31),
    )
    request = office.request(earned, 2026, [(date(2026, 2, 2), "first_half")])

    first = _reserve(office, request)
    second = _reserve(office, request)

    assert [row.leave_allocation_id for row in second] == [
        row.leave_allocation_id for row in first
    ]
    assert _count(db, nc_leave_allocation) == 1
    assert _count(db, nc_leave_transaction) == 2
    db.refresh(balance)
    assert balance.reserved_quantity == SESSION_QUANTITY
    assert balance.available_quantity == d("0.5000")


def test_reserve_does_not_commit_the_caller(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 31),
    )
    request = office.request(earned, 2026, [(date(2026, 2, 2), "first_half")])
    commits = {"count": 0}
    commit = db.commit

    def _commit(*args, **kwargs):
        commits["count"] += 1
        return commit(*args, **kwargs)

    db.commit = _commit
    try:
        _reserve(office, request)
    finally:
        db.commit = commit

    assert commits["count"] == 0
    assert db.in_transaction()
    db.rollback()
    assert _count(db, nc_leave_allocation) == 0


def test_posted_credit_validates_and_keeps_the_original(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )

    _post_credit(office, bucket, "upfront_credit")
    view = get_balance(
        db, job_code=office.employee.job_code, type_code="EL", leave_year=2026
    )

    assert view.credited_quantity == d("2.0000")
    assert view.accrued_quantity == d("2.0000")
    assert view.available_quantity == d("2.0000")
    assert view.buckets[0].original_quantity == d("2.0000")
    assert type(view.credited_quantity) is Decimal


def test_partial_credit_reversal_validates(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    first = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="monthly_accrual",
        record_credit=False,
    )
    second = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 2, 28),
        source="monthly_accrual",
        record_credit=False,
    )
    credit = _post_credit(office, first, "monthly_accrual")
    _post_credit(office, second, "monthly_accrual")
    reverse_transaction(
        db,
        transaction_id=credit.leave_transaction_id,
        idempotency_key=f"reverse-one-{uuid.uuid4()}",
        actor_kind="system",
    )

    view = get_balance(
        db, job_code=office.employee.job_code, type_code="EL", leave_year=2026
    )

    db.refresh(first)
    db.refresh(second)
    assert view.credited_quantity == d("2.0000")
    assert view.accrued_quantity == d("2.0000")
    assert view.available_quantity == d("2.0000")
    assert first.original_quantity == d("2.0000")
    assert second.original_quantity == d("2.0000")
    assert first.available_quantity == d("2.0000")


def test_complete_credit_reversal_validates_when_nothing_was_consumed(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )
    credit = _post_credit(office, bucket, "upfront_credit")
    reverse_transaction(
        db,
        transaction_id=credit.leave_transaction_id,
        idempotency_key=f"reverse-all-{uuid.uuid4()}",
        actor_kind="system",
    )

    view = get_balance(
        db, job_code=office.employee.job_code, type_code="EL", leave_year=2026
    )

    db.refresh(bucket)
    assert view.credited_quantity == ZERO
    assert view.accrued_quantity == ZERO
    assert view.available_quantity == ZERO
    assert view.reserved_quantity == ZERO
    assert view.used_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")
    assert bucket.available_quantity == d("2.0000")


def test_invalid_reversal_and_ledger_mismatch_are_detected(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )
    credit = _post_credit(office, bucket, "upfront_credit")
    db.add(
        nc_leave_transaction(
            job_code=balance.job_code,
            leave_type_id=balance.leave_type_id,
            type_code=balance.type_code,
            leave_year=balance.leave_year,
            leave_balance_bucket_id=bucket.leave_balance_bucket_id,
            actor_kind="system",
            entry_type="reversal",
            credited_delta=d("-1.0000"),
            reverses_transaction_id=credit.leave_transaction_id,
            idempotency_key=f"bad-reversal-{uuid.uuid4()}",
        )
    )
    balance.credited_quantity = d("1.0000")
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="not the opposite"):
        validate_balance(db, balance)
    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("1.0000")
    assert bucket.original_quantity == d("2.0000")

    db.rollback()
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="1.0000",
        credit_date=date(2026, 3, 31),
    )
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
    balance.expired_quantity = ZERO
    bucket.expired_quantity = ZERO
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="expired_quantity does not match"):
        validate_balance(db, balance)
    db.refresh(balance)
    db.refresh(bucket)
    assert balance.expired_quantity == ZERO
    assert bucket.expired_quantity == ZERO
    assert bucket.original_quantity == d("1.0000")


def test_carry_forward_reversal_validates(db):
    office = Office(db)
    earned = _earned(office)
    source_balance = office.snapshot(earned, 2025)
    source = office.bucket(
        source_balance,
        original="2.0000",
        credit_date=date(2025, 12, 31),
        source="monthly_accrual",
    )
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 1),
        source="carry_forward",
        source_bucket=source,
        source_credit_date=date(2025, 12, 31),
        applied_cap="30.0000",
        record_credit=False,
    )
    credit = _post_credit(office, bucket, "carry_forward_in")
    validate_balance(db, balance)
    reverse_transaction(
        db,
        transaction_id=credit.leave_transaction_id,
        idempotency_key=f"reverse-carry-{uuid.uuid4()}",
        actor_kind="system",
    )

    view = get_balance(
        db, job_code=office.employee.job_code, type_code="EL", leave_year=2026
    )

    db.refresh(bucket)
    db.refresh(source)
    assert view.credited_quantity == ZERO
    assert view.carried_in_quantity == ZERO
    assert view.accrued_quantity == ZERO
    assert view.available_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")
    assert source.original_quantity == d("2.0000")


def test_original_quantity_does_not_replace_a_missing_credit(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )
    balance.credited_quantity = d("2.0000")
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="credit ledger entry is missing"):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("2.0000")
    assert bucket.original_quantity == d("2.0000")


def test_a_different_entry_type_is_not_the_expected_credit(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 1),
        source="upfront",
        record_credit=False,
    )
    db.add(_movement(bucket, entry_type="monthly_accrual", credited_delta=d("2.0000")))
    balance.credited_quantity = d("2.0000")
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="credit ledger entry is missing"):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("2.0000")
    assert bucket.original_quantity == d("2.0000")


def test_a_non_credit_movement_does_not_replace_the_opening_credit(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="1.0000",
        credit_date=date(2026, 3, 31),
        record_credit=False,
    )
    db.add(_movement(bucket, entry_type="expiry", expired_delta=d("0.5000")))
    balance.credited_quantity = d("1.0000")
    balance.expired_quantity = d("0.5000")
    bucket.expired_quantity = d("0.5000")
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="credit ledger entry is missing"):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("1.0000")
    assert balance.expired_quantity == d("0.5000")
    assert bucket.original_quantity == d("1.0000")


def test_carry_forward_requires_its_opening_credit(db):
    office = Office(db)
    earned = _earned(office)
    source_balance = office.snapshot(earned, 2025)
    source = office.bucket(
        source_balance,
        original="2.0000",
        credit_date=date(2025, 12, 31),
        source="monthly_accrual",
    )
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 1),
        source="carry_forward",
        source_bucket=source,
        source_credit_date=date(2025, 12, 31),
        applied_cap="30.0000",
        record_credit=False,
    )
    db.add(_movement(bucket, entry_type="monthly_accrual", credited_delta=d("2.0000")))
    balance.credited_quantity = d("2.0000")
    balance.carried_in_quantity = d("2.0000")
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="credit ledger entry is missing"):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("2.0000")
    assert balance.carried_in_quantity == d("2.0000")
    assert bucket.original_quantity == d("2.0000")


def test_a_movement_is_not_reversed_more_than_once(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )
    credit = _post_credit(office, bucket, "upfront_credit")
    reverse_transaction(
        db,
        transaction_id=credit.leave_transaction_id,
        idempotency_key=f"reverse-once-{uuid.uuid4()}",
        actor_kind="system",
    )
    db.add(
        _movement(
            bucket,
            entry_type="reversal",
            credited_delta=d("-2.0000"),
            reverses_transaction_id=credit.leave_transaction_id,
        )
    )
    db.flush()

    with pytest.raises(
        BalanceConsistencyError, match="reversed more than once"
    ):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")


def test_reversal_of_a_reversal_does_not_reference_the_original(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )
    credit = _post_credit(office, bucket, "upfront_credit")
    reversal = reverse_transaction(
        db,
        transaction_id=credit.leave_transaction_id,
        idempotency_key=f"reverse-credit-{uuid.uuid4()}",
        actor_kind="system",
    )
    reverse_transaction(
        db,
        transaction_id=reversal.leave_transaction_id,
        idempotency_key=f"reverse-reversal-{uuid.uuid4()}",
        actor_kind="system",
    )

    with pytest.raises(BalanceConsistencyError, match="original movement"):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("2.0000")
    assert bucket.original_quantity == d("2.0000")


def test_credit_reversal_must_reference_the_opening_credit(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 1),
        source="upfront",
        record_credit=False,
    )
    _post_credit(office, bucket, "upfront_credit")
    other = _movement(
        bucket, entry_type="hr_adjustment", credited_delta=d("2.0000")
    )
    db.add(other)
    db.flush()
    db.add(
        _movement(
            bucket,
            entry_type="reversal",
            credited_delta=d("-2.0000"),
            reverses_transaction_id=other.leave_transaction_id,
        )
    )
    db.flush()

    with pytest.raises(BalanceConsistencyError, match="opening credit"):
        validate_balance(db, balance)

    db.refresh(balance)
    db.refresh(bucket)
    assert balance.credited_quantity == d("2.0000")
    assert bucket.original_quantity == d("2.0000")


def _reverse(office: Office, transaction: nc_leave_transaction) -> nc_leave_transaction:
    return reverse_transaction(
        office.session,
        transaction_id=transaction.leave_transaction_id,
        idempotency_key=f"reverse-{uuid.uuid4()}",
        actor_kind="system",
    )


def test_completely_reversed_credit_cannot_be_reserved(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="upfront",
        record_credit=False,
    )
    _reverse(office, _post_credit(office, bucket, "upfront_credit"))
    request = office.request(earned, 2026, [(date(2026, 2, 2), "first_half")])

    chosen = eligible_buckets(
        db,
        job_code=office.employee.job_code,
        type_code="EL",
        leave_year=2026,
        on=date(2026, 2, 2),
    )
    with pytest.raises(InsufficientBalance, match="insufficient"):
        _reserve(office, request)

    db.refresh(balance)
    db.refresh(bucket)
    assert chosen == ()
    assert _count(db, nc_leave_allocation) == 0
    assert balance.credited_quantity == ZERO
    assert balance.available_quantity == ZERO
    assert balance.reserved_quantity == ZERO
    assert bucket.original_quantity == d("2.0000")
    assert bucket.available_quantity == d("2.0000")
    assert bucket.reserved_quantity == ZERO


def test_partial_reversal_funds_only_the_remaining_effective_quantity(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    reversed_bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 31),
        source="monthly_accrual",
        record_credit=False,
    )
    _reverse(office, _post_credit(office, reversed_bucket, "monthly_accrual"))
    live = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 2, 28),
    )
    too_much = office.request(
        earned,
        2026,
        [
            (date(2026, 3, 2), "first_half"),
            (date(2026, 3, 2), "second_half"),
        ],
    )
    chosen = eligible_buckets(
        db,
        job_code=office.employee.job_code,
        type_code="EL",
        leave_year=2026,
        on=date(2026, 3, 2),
    )

    with pytest.raises(InsufficientBalance, match="insufficient"):
        _reserve(office, too_much)

    assert [bucket.leave_balance_bucket_id for bucket in chosen] == [
        live.leave_balance_bucket_id
    ]
    assert _count(db, nc_leave_allocation) == 0
    db.refresh(reversed_bucket)
    db.refresh(live)
    assert reversed_bucket.reserved_quantity == ZERO
    assert reversed_bucket.original_quantity == d("2.0000")
    assert reversed_bucket.available_quantity == d("2.0000")
    assert live.reserved_quantity == ZERO

    request = office.request(earned, 2026, [(date(2026, 3, 3), "first_half")])
    allocations = _reserve(office, request)

    assert [row.leave_balance_bucket_id for row in allocations] == [
        live.leave_balance_bucket_id
    ]
    assert allocations[0].quantity == SESSION_QUANTITY
    db.refresh(balance)
    db.refresh(reversed_bucket)
    db.refresh(live)
    assert balance.reserved_quantity == SESSION_QUANTITY
    assert balance.available_quantity == ZERO
    assert reversed_bucket.reserved_quantity == ZERO
    assert live.reserved_quantity == SESSION_QUANTITY
    assert live.available_quantity == ZERO


def test_fifo_split_skips_a_reversed_credit(db):
    office = Office(db)
    earned = _earned(office)
    balance = office.snapshot(earned, 2026)
    first = office.bucket(
        balance,
        original="0.2000",
        credit_date=date(2026, 1, 31),
    )
    reversed_bucket = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 2, 15),
        source="upfront",
        record_credit=False,
    )
    _reverse(office, _post_credit(office, reversed_bucket, "upfront_credit"))
    second = office.bucket(
        balance,
        original="1.0000",
        credit_date=date(2026, 2, 28),
    )
    request = office.request(earned, 2026, [(date(2026, 3, 2), "first_half")])

    allocations = _reserve(office, request)

    assert [row.quantity for row in allocations] == [d("0.2000"), d("0.3000")]
    assert [row.leave_balance_bucket_id for row in allocations] == [
        first.leave_balance_bucket_id,
        second.leave_balance_bucket_id,
    ]
    db.refresh(reversed_bucket)
    assert reversed_bucket.reserved_quantity == ZERO
    assert reversed_bucket.original_quantity == d("2.0000")
    assert reversed_bucket.available_quantity == d("2.0000")


def test_reversed_carry_forward_cannot_be_consumed(db):
    office = Office(db)
    earned = _earned(office)
    source_balance = office.snapshot(earned, 2025)
    source = office.bucket(
        source_balance,
        original="2.0000",
        credit_date=date(2025, 12, 31),
        source="monthly_accrual",
    )
    balance = office.snapshot(earned, 2026)
    carry = office.bucket(
        balance,
        original="2.0000",
        credit_date=date(2026, 1, 1),
        source="carry_forward",
        source_bucket=source,
        source_credit_date=date(2025, 12, 31),
        applied_cap="30.0000",
        record_credit=False,
    )
    _reverse(office, _post_credit(office, carry, "carry_forward_in"))
    month = office.bucket(
        balance,
        original="0.5000",
        credit_date=date(2026, 1, 31),
    )
    request = office.request(earned, 2026, [(date(2026, 2, 2), "first_half")])
    chosen = eligible_buckets(
        db,
        job_code=office.employee.job_code,
        type_code="EL",
        leave_year=2026,
        on=date(2026, 2, 2),
    )

    allocations = _reserve(office, request)

    assert [bucket.leave_balance_bucket_id for bucket in chosen] == [
        month.leave_balance_bucket_id
    ]
    assert [row.leave_balance_bucket_id for row in allocations] == [
        month.leave_balance_bucket_id
    ]
    db.refresh(balance)
    db.refresh(carry)
    db.refresh(month)
    assert balance.credited_quantity == d("0.5000")
    assert balance.carried_in_quantity == ZERO
    assert balance.available_quantity == ZERO
    assert carry.original_quantity == d("2.0000")
    assert carry.available_quantity == d("2.0000")
    assert carry.reserved_quantity == ZERO
    assert month.reserved_quantity == SESSION_QUANTITY


class TestPostgresBalance:
    """Same reservation rules on nucleus_alembic_scratch."""

    def test_split_replay_and_database_identity(self, postgres_db):
        current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
        assert current == "nucleus_alembic_scratch"
        office = Office(postgres_db)
        earned = _earned(office)
        balance = office.snapshot(earned, 2026)
        first = office.bucket(
            balance,
            original="0.2000",
            credit_date=date(2026, 1, 31),
        )
        second = office.bucket(
            balance,
            original="1.0000",
            credit_date=date(2026, 2, 28),
        )
        request = office.request(earned, 2026, [(date(2026, 3, 2), "first_half")])

        allocations = _reserve(office, request)
        replay = _reserve(office, request)

        assert [row.quantity for row in allocations] == [d("0.2000"), d("0.3000")]
        assert [row.leave_balance_bucket_id for row in allocations] == [
            first.leave_balance_bucket_id,
            second.leave_balance_bucket_id,
        ]
        assert [row.leave_allocation_id for row in replay] == [
            row.leave_allocation_id for row in allocations
        ]
        postgres_db.refresh(balance)
        assert type(balance.available_quantity) is Decimal
        assert balance.available_quantity == d("0.7000")
        assert balance.reserved_quantity == SESSION_QUANTITY
        assert balance.used_quantity == ZERO
        assert _count(postgres_db, nc_leave_transaction) == 4
        assert postgres_db.get_bind().dialect.name == "postgresql"

    def test_complete_credit_reversal_on_the_scratch_database(self, postgres_db):
        current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
        assert current == "nucleus_alembic_scratch"
        office = Office(postgres_db)
        earned = _earned(office)
        balance = office.snapshot(earned, 2026)
        bucket = office.bucket(
            balance,
            original="2.0000",
            credit_date=date(2026, 1, 31),
            source="upfront",
            record_credit=False,
        )
        credit = _post_credit(office, bucket, "upfront_credit")
        reverse_transaction(
            postgres_db,
            transaction_id=credit.leave_transaction_id,
            idempotency_key=f"pg-reverse-{uuid.uuid4()}",
            actor_kind="system",
        )

        view = get_balance(
            postgres_db,
            job_code=office.employee.job_code,
            type_code="EL",
            leave_year=2026,
        )

        postgres_db.refresh(bucket)
        assert type(view.credited_quantity) is Decimal
        assert view.credited_quantity == ZERO
        assert view.available_quantity == ZERO
        assert bucket.original_quantity == d("2.0000")
        assert bucket.available_quantity == d("2.0000")

    def test_reversed_credit_is_not_reserved_on_the_scratch_database(
        self, postgres_db
    ):
        current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
        assert current == "nucleus_alembic_scratch"
        office = Office(postgres_db)
        earned = _earned(office)
        source_balance = office.snapshot(earned, 2025)
        source = office.bucket(
            source_balance,
            original="2.0000",
            credit_date=date(2025, 12, 31),
        )
        balance = office.snapshot(earned, 2026)
        carry = office.bucket(
            balance,
            original="2.0000",
            credit_date=date(2026, 1, 1),
            source="carry_forward",
            source_bucket=source,
            source_credit_date=date(2025, 12, 31),
            applied_cap="30.0000",
            record_credit=False,
        )
        _reverse(office, _post_credit(office, carry, "carry_forward_in"))
        reversed_credit = office.bucket(
            balance,
            original="2.0000",
            credit_date=date(2026, 1, 15),
            source="upfront",
            record_credit=False,
        )
        _reverse(office, _post_credit(office, reversed_credit, "upfront_credit"))
        blocked = office.request(earned, 2026, [(date(2026, 2, 2), "first_half")])

        chosen = eligible_buckets(
            postgres_db,
            job_code=office.employee.job_code,
            type_code="EL",
            leave_year=2026,
            on=date(2026, 2, 2),
        )
        with pytest.raises(InsufficientBalance, match="insufficient"):
            _reserve(office, blocked)

        assert chosen == ()
        assert _count(postgres_db, nc_leave_allocation) == 0
        postgres_db.refresh(carry)
        postgres_db.refresh(reversed_credit)
        assert carry.reserved_quantity == ZERO
        assert reversed_credit.reserved_quantity == ZERO
        assert type(carry.available_quantity) is Decimal
        assert carry.available_quantity == d("2.0000")
        assert reversed_credit.original_quantity == d("2.0000")

        month = office.bucket(
            balance,
            original="0.5000",
            credit_date=date(2026, 1, 31),
        )
        request = office.request(earned, 2026, [(date(2026, 2, 3), "second_half")])
        allocations = _reserve(office, request)

        assert [row.leave_balance_bucket_id for row in allocations] == [
            month.leave_balance_bucket_id
        ]
        assert allocations[0].quantity == SESSION_QUANTITY
        postgres_db.refresh(balance)
        postgres_db.refresh(carry)
        postgres_db.refresh(reversed_credit)
        assert type(balance.available_quantity) is Decimal
        assert balance.credited_quantity == d("0.5000")
        assert balance.carried_in_quantity == ZERO
        assert balance.available_quantity == ZERO
        assert carry.reserved_quantity == ZERO
        assert reversed_credit.reserved_quantity == ZERO
        assert carry.original_quantity == d("2.0000")
