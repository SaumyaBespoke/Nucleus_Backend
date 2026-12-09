"""Expiry notices and approval reminders on nucleus_alembic_scratch.

The commands commit their own sessions. These tests seed rows, prove a
later connection can see them, and delete only the rows they inserted.
"""

import itertools
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_notification import (
    nc_leave_outbox,
    nc_notification,
)
from models.leave_policy import nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_request
from models.user import nc_user
from services.leave.commands import EmployeeBatchError, execute_command
from services.leave.notice_service import (
    NoticeError,
    insert_approval_reminder,
    insert_expiry_notice,
    plan_approval_reminders,
    plan_expiry_notices,
)
from services.leave.outbox_service import deliver_claimed

_CODES = itertools.count(490000)
TWO_HALF = Decimal("2.5000")
ONE = Decimal("1.0000")
FIVE = Decimal("5.0000")
SIXTEEN = Decimal("16.0000")
THIRTY = Decimal("30.0000")
THIRTY_ONE = Decimal("31.0000")
SEVEN = Decimal("7.0000")
NOTICE_DAY = date(2026, 12, 1)
SEVEN_DAY = date(2026, 12, 24)
QUIET_DAY = date(2026, 12, 2)
DUE_DAY = date(2026, 11, 8)
BEFORE_DUE = date(2026, 11, 7)
LATER_DUE = date(2026, 11, 9)


def _require_scratch(session) -> None:
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)


def _maker(engine):
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _prepare(engine) -> None:
    with engine.begin() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(f"Refusing database {current!r}.", pytrace=False)
        nc_leave_outbox.__table__.create(connection, checkfirst=True)
        nc_notification.__table__.create(connection, checkfirst=True)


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


def _employee(session, *, deleted: bool = False) -> nc_EmployeeDetails:
    user = _user(session)
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Notice",
        deleted=deleted,
    )
    session.add(employee)
    session.flush()
    return employee


def _policy(
    session,
    *,
    year: int,
    effective_to: date | None,
    lead_days,
    reminder_days,
) -> nc_leave_policy:
    policy = nc_leave_policy(
        version_number=next(_CODES),
        effective_from=date(year, 1, 1),
        effective_to=effective_to,
        leave_year_start_month=1,
        leave_year_start_day=1,
        saturday_is_weekend=True,
        sunday_is_weekend=True,
        retroactive_window_days=7,
        expiry_notice_lead_days=lead_days,
        approval_reminder_after_days=reminder_days,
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


def _type_id(session, policy_id, type_code: str):
    return session.scalars(
        select(nc_leave_type.leave_type_id).where(
            nc_leave_type.leave_policy_id == policy_id,
            nc_leave_type.type_code == type_code,
        )
    ).one()


def _balance(session, employee, policy_id, type_code: str, year: int, credited: Decimal):
    row = nc_leave_balance(
        job_code=employee.job_code,
        leave_type_id=_type_id(session, policy_id, type_code),
        type_code=type_code,
        leave_year=year,
        credited_quantity=credited,
    )
    session.add(row)
    session.flush()
    return row


def _request(
    session,
    employee,
    policy_id,
    *,
    status: str,
    submitted_at: datetime,
    routed_to: str,
    approver,
) -> nc_leave_request:
    request = nc_leave_request(
        job_code=employee.job_code,
        leave_policy_id=policy_id,
        leave_type_id=_type_id(session, policy_id, "CL"),
        type_code="CL",
        leave_year=2026,
        status=status,
        is_retroactive=False,
        retroactive_window_days=7,
        is_hr_exception=False,
        routed_to=routed_to,
        assigned_approver_user_id=approver,
        submitted_by_user_id=employee.user_id,
        start_date=date(2026, 11, 16),
        end_date=date(2026, 11, 16),
        total_quantity=ONE,
        reservation_cycle=1,
    )
    session.add(request)
    session.flush()
    request.submitted_at = submitted_at
    session.flush()
    return request


def _commit_seed(engine, build):
    session = _maker(engine)()
    try:
        _require_scratch(session)
        identity = build(session)
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            if "uq_nc_leave_policy_one_current" in str(getattr(exc, "orig", exc)):
                pytest.fail(
                    "A current leave policy already exists in the scratch schema. "
                    "Refusing to change it.",
                    pytrace=False,
                )
            raise
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _delete(engine, identity: dict) -> None:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        outbox_ids = list(
            session.scalars(
                select(nc_leave_outbox.outbox_id).where(
                    nc_leave_outbox.job_code.in_(identity["job_codes"])
                )
            ).all()
        )
        if outbox_ids:
            session.execute(
                delete(nc_notification).where(nc_notification.outbox_id.in_(outbox_ids))
            )
        session.execute(
            delete(nc_leave_outbox).where(
                nc_leave_outbox.job_code.in_(identity["job_codes"])
            )
        )
        if identity["request_ids"]:
            session.execute(
                delete(nc_leave_request).where(
                    nc_leave_request.leave_request_code.in_(identity["request_ids"])
                )
            )
        session.execute(
            delete(nc_leave_balance).where(
                nc_leave_balance.job_code.in_(identity["job_codes"])
            )
        )
        session.execute(
            delete(nc_leave_type).where(
                nc_leave_type.leave_policy_id.in_(identity["policy_ids"])
            )
        )
        session.execute(
            delete(nc_leave_policy).where(
                nc_leave_policy.leave_policy_id.in_(identity["policy_ids"])
            )
        )
        session.execute(
            delete(nc_EmployeeDetails).where(
                nc_EmployeeDetails.job_code.in_(identity["job_codes"])
            )
        )
        session.execute(delete(nc_user).where(nc_user.user_id.in_(identity["user_ids"])))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _scope_expiry(monkeypatch, job_codes):
    allowed = set(job_codes)

    def planned(session, on):
        return tuple(
            item for item in plan_expiry_notices(session, on) if item.job_code in allowed
        )

    monkeypatch.setattr("services.leave.commands.plan_expiry_notices", planned)


def _scope_reminders(monkeypatch, request_ids):
    allowed = set(request_ids)

    def planned(session, on, at=None):
        return tuple(
            item
            for item in plan_approval_reminders(session, on, at=at)
            if item.leave_request_code in allowed
        )

    monkeypatch.setattr("services.leave.commands.plan_approval_reminders", planned)


def _rows(engine, job_codes):
    session = _maker(engine)()
    try:
        _require_scratch(session)
        rows = session.scalars(
            select(nc_leave_outbox)
            .where(nc_leave_outbox.job_code.in_(job_codes))
            .order_by(nc_leave_outbox.idempotency_key)
        ).all()
        return [
            {
                "key": row.idempotency_key,
                "event_type": row.event_type,
                "status": row.status,
                "job_code": row.job_code,
                "request_id": row.leave_request_code,
                "payload": dict(row.payload),
            }
            for row in rows
        ]
    finally:
        session.close()


def _credited(engine, job_code, type_code, year) -> Decimal:
    session = _maker(engine)()
    try:
        _require_scratch(session)
        balance = session.scalars(
            select(nc_leave_balance).where(
                nc_leave_balance.job_code == job_code,
                nc_leave_balance.type_code == type_code,
                nc_leave_balance.leave_year == year,
            )
        ).one()
        return balance.credited_quantity
    finally:
        session.close()


def test_expiry_notices_follow_the_policy_and_do_not_repeat(postgres_engine, monkeypatch):
    _prepare(postgres_engine)

    def build(session):
        closed = _policy(
            session,
            year=2024,
            effective_to=date(2024, 12, 31),
            lead_days=None,
            reminder_days=None,
        )
        current = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=[30],
            reminder_days=None,
        )
        active = _employee(session)
        gone = _employee(session, deleted=True)
        carried = _employee(session)
        _balance(session, active, closed.leave_policy_id, "CL", 2024, ONE)
        _balance(session, active, current.leave_policy_id, "CL", 2026, TWO_HALF)
        _balance(session, active, current.leave_policy_id, "EL", 2026, SIXTEEN)
        _balance(session, gone, current.leave_policy_id, "CL", 2026, FIVE)
        _balance(session, carried, current.leave_policy_id, "EL", 2026, THIRTY_ONE)
        return {
            "policy_ids": (closed.leave_policy_id, current.leave_policy_id),
            "job_codes": (active.job_code, gone.job_code, carried.job_code),
            "user_ids": (active.user_id, gone.user_id, carried.user_id),
            "request_ids": (),
            "reviewer_ids": (),
            "active": active.job_code,
            "carried": carried.job_code,
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        _scope_expiry(monkeypatch, identity["job_codes"])
        factory = _maker(postgres_engine)
        assert (
            execute_command(
                ["expiry-notices", "--on", "2024-12-01"],
                session_factory=factory,
            )
            == "expiry-notices 2024-12-01"
        )
        assert (
            execute_command(
                ["expiry-notices", "--on", NOTICE_DAY.isoformat()],
                session_factory=factory,
            )
            == "expiry-notices 2026-12-01"
        )
        assert (
            execute_command(
                ["expiry-notices", "--on", QUIET_DAY.isoformat()],
                session_factory=factory,
            )
            == "expiry-notices 2026-12-02"
        )
        execute_command(
            ["expiry-notices", "--on", NOTICE_DAY.isoformat()],
            session_factory=factory,
        )
        rows = _rows(postgres_engine, identity["job_codes"])
        keys = {row["key"]: row for row in rows}
        expected = {
            f"leave_expiry_upcoming:{identity['active']}:CL:2024:2024-12-01",
            f"leave_expiry_upcoming:{identity['active']}:CL:2026:2026-12-01",
            f"leave_expiry_upcoming:{identity['carried']}:EL:2026:2026-12-01",
        }
        assert set(keys) == expected
        assert all(row["event_type"] == "leave_expiry_upcoming" for row in rows)
        assert all(row["status"] == "pending" for row in rows)
        assert keys[f"leave_expiry_upcoming:{identity['active']}:CL:2026:2026-12-01"]["payload"][
            "quantity"
        ] == "2.5"
        el_payload = keys[
            f"leave_expiry_upcoming:{identity['carried']}:EL:2026:2026-12-01"
        ]["payload"]
        assert el_payload["quantity"] == "1"
        assert el_payload["user_id"]
        assert "Notice" not in str(el_payload)
        assert "@" not in str(el_payload)
        assert _credited(postgres_engine, identity["active"], "CL", 2026) == TWO_HALF
        assert _credited(postgres_engine, identity["carried"], "EL", 2026) == THIRTY_ONE
    finally:
        _delete(postgres_engine, identity)


def test_thirty_and_seven_day_warnings_stay_distinct(postgres_engine, monkeypatch):
    _prepare(postgres_engine)

    def build(session):
        policy = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=[30, 7],
            reminder_days=None,
        )
        employee = _employee(session)
        _balance(session, employee, policy.leave_policy_id, "CL", 2026, TWO_HALF)
        _balance(session, employee, policy.leave_policy_id, "EL", 2026, SIXTEEN)
        return {
            "policy_ids": (policy.leave_policy_id,),
            "job_codes": (employee.job_code,),
            "user_ids": (employee.user_id,),
            "request_ids": (),
            "reviewer_ids": (),
            "job_code": employee.job_code,
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        _scope_expiry(monkeypatch, identity["job_codes"])
        factory = _maker(postgres_engine)
        for day in (NOTICE_DAY, SEVEN_DAY, NOTICE_DAY, SEVEN_DAY):
            execute_command(
                ["expiry-notices", "--on", day.isoformat()],
                session_factory=factory,
            )
        rows = _rows(postgres_engine, identity["job_codes"])
        keys = {row["key"]: row for row in rows}
        thirty = f"leave_expiry_upcoming:{identity['job_code']}:CL:2026:2026-12-01"
        seven = f"leave_expiry_upcoming:{identity['job_code']}:CL:2026:2026-12-24"
        assert set(keys) == {thirty, seven}
        assert keys[thirty]["payload"]["quantity"] == "2.5"
        assert keys[seven]["payload"]["quantity"] == "2.5"
        assert keys[thirty]["payload"]["notice_date"] == "2026-12-01"
        assert keys[seven]["payload"]["notice_date"] == "2026-12-24"
        assert _credited(postgres_engine, identity["job_code"], "CL", 2026) == TWO_HALF
        assert _credited(postgres_engine, identity["job_code"], "EL", 2026) == SIXTEEN
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            requests = session.scalars(
                select(nc_leave_request).where(
                    nc_leave_request.job_code == identity["job_code"]
                )
            ).all()
            buckets = session.scalars(
                select(nc_leave_balance_bucket)
                .join(
                    nc_leave_balance,
                    nc_leave_balance.leave_balance_id
                    == nc_leave_balance_bucket.leave_balance_id,
                )
                .where(nc_leave_balance.job_code == identity["job_code"])
            ).all()
            assert requests == []
            assert buckets == []
        finally:
            session.close()
    finally:
        _delete(postgres_engine, identity)


def test_expiry_insert_rolls_back_and_a_replay_does_not_duplicate(postgres_engine):
    _prepare(postgres_engine)

    def build(session):
        policy = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=[30],
            reminder_days=None,
        )
        employee = _employee(session)
        _balance(session, employee, policy.leave_policy_id, "CL", 2026, ONE)
        from services.leave.notice_service import ExpiryNotice

        return {
            "policy_ids": (policy.leave_policy_id,),
            "job_codes": (employee.job_code,),
            "user_ids": (employee.user_id,),
            "request_ids": (),
            "reviewer_ids": (),
            "notice": ExpiryNotice(employee.job_code, "CL", 2026, NOTICE_DAY),
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            assert insert_expiry_notice(session, identity["notice"]) == "posted"
            session.rollback()
        finally:
            session.close()
        assert _rows(postgres_engine, identity["job_codes"]) == []

        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            assert insert_expiry_notice(session, identity["notice"]) == "posted"
            session.commit()
        finally:
            session.close()
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            assert insert_expiry_notice(session, identity["notice"]) == "replayed"
            session.commit()
        finally:
            session.close()
        assert len(_rows(postgres_engine, identity["job_codes"])) == 1
        assert _credited(postgres_engine, identity["job_codes"][0], "CL", 2026) == ONE
    finally:
        _delete(postgres_engine, identity)


def test_expiry_command_keeps_committed_notices_when_one_employee_fails(
    postgres_engine, monkeypatch
):
    _prepare(postgres_engine)

    def build(session):
        policy = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=[30],
            reminder_days=None,
        )
        first = _employee(session)
        second = _employee(session)
        _balance(session, first, policy.leave_policy_id, "CL", 2026, ONE)
        _balance(session, second, policy.leave_policy_id, "CL", 2026, ONE)
        return {
            "policy_ids": (policy.leave_policy_id,),
            "job_codes": (first.job_code, second.job_code),
            "user_ids": (first.user_id, second.user_id),
            "request_ids": (),
            "reviewer_ids": (),
            "second": second.job_code,
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        _scope_expiry(monkeypatch, identity["job_codes"])
        from services.leave import commands as command_module

        real_insert = command_module.insert_expiry_notice

        def fail_second(session, notice):
            if notice.job_code == identity["second"]:
                raise RuntimeError("forced notice failure")
            return real_insert(session, notice)

        monkeypatch.setattr(command_module, "insert_expiry_notice", fail_second)
        with pytest.raises(EmployeeBatchError) as caught:
            execute_command(
                ["expiry-notices", "--on", NOTICE_DAY.isoformat()],
                session_factory=_maker(postgres_engine),
            )
        assert [item.job_code for item in caught.value.failures] == [identity["second"]]
        assert "Notice" not in str(caught.value)
        posted = _rows(postgres_engine, identity["job_codes"])
        assert len(posted) == 1
        assert posted[0]["job_code"] != identity["second"]

        monkeypatch.setattr(command_module, "insert_expiry_notice", real_insert)
        _scope_expiry(monkeypatch, identity["job_codes"])
        execute_command(
            ["expiry-notices", "--on", NOTICE_DAY.isoformat()],
            session_factory=_maker(postgres_engine),
        )
        retried = _rows(postgres_engine, identity["job_codes"])
        assert len(retried) == 2
        assert {row["key"] for row in retried} == {
            f"leave_expiry_upcoming:{job_code}:CL:2026:2026-12-01"
            for job_code in identity["job_codes"]
        }
    finally:
        _delete(postgres_engine, identity)


def test_null_or_empty_expiry_interval_inserts_nothing(postgres_engine, monkeypatch):
    _prepare(postgres_engine)

    def build(session):
        policy = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=None,
            reminder_days=None,
        )
        employee = _employee(session)
        _balance(session, employee, policy.leave_policy_id, "CL", 2026, FIVE)
        return {
            "policy_ids": (policy.leave_policy_id,),
            "job_codes": (employee.job_code,),
            "user_ids": (employee.user_id,),
            "request_ids": (),
            "reviewer_ids": (),
            "policy_id": policy.leave_policy_id,
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        _scope_expiry(monkeypatch, identity["job_codes"])
        execute_command(
            ["expiry-notices", "--on", NOTICE_DAY.isoformat()],
            session_factory=_maker(postgres_engine),
        )
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            policy = session.get(nc_leave_policy, identity["policy_id"])
            policy.expiry_notice_lead_days = []
            session.commit()
        finally:
            session.close()
        execute_command(
            ["expiry-notices", "--on", NOTICE_DAY.isoformat()],
            session_factory=_maker(postgres_engine),
        )
        assert _rows(postgres_engine, identity["job_codes"]) == []
    finally:
        _delete(postgres_engine, identity)


def test_ambiguous_year_policy_inserts_nothing(postgres_engine):
    _prepare(postgres_engine)

    def build(session):
        closed = _policy(
            session,
            year=2026,
            effective_to=date(2026, 12, 31),
            lead_days=None,
            reminder_days=None,
        )
        current = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=[30],
            reminder_days=None,
        )
        employee = _employee(session)
        _balance(session, employee, current.leave_policy_id, "CL", 2026, ONE)
        return {
            "policy_ids": (closed.leave_policy_id, current.leave_policy_id),
            "job_codes": (employee.job_code,),
            "user_ids": (employee.user_id,),
            "request_ids": (),
            "reviewer_ids": (),
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            with pytest.raises(NoticeError, match="ambiguous"):
                plan_expiry_notices(session, NOTICE_DAY)
            session.rollback()
        finally:
            session.close()
        assert _rows(postgres_engine, identity["job_codes"]) == []
    finally:
        _delete(postgres_engine, identity)


def test_reminders_use_one_threshold_and_the_approval_route(postgres_engine, monkeypatch):
    _prepare(postgres_engine)
    eastern = timezone(timedelta(hours=-5))

    def build(session):
        policy = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=None,
            reminder_days=7,
        )
        manager = _user(session)
        active = _user(session)
        inactive = _user(session)
        active.accessLevel = 5
        inactive.accessLevel = 1
        session.flush()
        staff = _employee(session)
        routed = _employee(session)
        gone = _employee(session, deleted=True)
        shifted = _employee(session)
        closed = _employee(session)
        gone_request = _request(
            session,
            gone,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
            routed_to="manager",
            approver=manager.user_id,
        )
        waiting = _request(
            session,
            staff,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 11, 1, 22, 30, tzinfo=timezone.utc),
            routed_to="manager",
            approver=manager.user_id,
        )
        hr_request = _request(
            session,
            routed,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 11, 1, 8, tzinfo=timezone.utc),
            routed_to="hr",
            approver=None,
        )
        later = _request(
            session,
            shifted,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 11, 1, 20, 0, tzinfo=eastern),
            routed_to="manager",
            approver=manager.user_id,
        )
        approved = _request(
            session,
            closed,
            policy.leave_policy_id,
            status="approved",
            submitted_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
            routed_to="manager",
            approver=manager.user_id,
        )
        return {
            "policy_ids": (policy.leave_policy_id,),
            "job_codes": (
                staff.job_code,
                routed.job_code,
                gone.job_code,
                shifted.job_code,
                closed.job_code,
            ),
            "user_ids": (
                staff.user_id,
                routed.user_id,
                gone.user_id,
                shifted.user_id,
                closed.user_id,
                manager.user_id,
                active.user_id,
                inactive.user_id,
            ),
            "request_ids": (
                waiting.leave_request_code,
                hr_request.leave_request_code,
                gone_request.leave_request_code,
                later.leave_request_code,
                approved.leave_request_code,
            ),
            "reviewer_ids": (active.user_id, inactive.user_id),
            "waiting": waiting.leave_request_code,
            "hr_request": hr_request.leave_request_code,
            "later": later.leave_request_code,
            "manager_id": manager.user_id,
            "active_id": active.user_id,
            "inactive_id": inactive.user_id,
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        _scope_reminders(monkeypatch, identity["request_ids"])
        factory = _maker(postgres_engine)
        execute_command(
            ["approval-reminders", "--on", BEFORE_DUE.isoformat()],
            session_factory=factory,
        )
        assert _rows(postgres_engine, identity["job_codes"]) == []
        execute_command(
            ["approval-reminders", "--on", DUE_DAY.isoformat()],
            session_factory=factory,
        )
        execute_command(
            ["approval-reminders", "--on", DUE_DAY.isoformat()],
            session_factory=factory,
        )
        first = {row["request_id"]: row for row in _rows(postgres_engine, identity["job_codes"])}
        assert set(first) == {identity["waiting"], identity["hr_request"]}
        manager_payload = first[identity["waiting"]]["payload"]
        assert manager_payload["routed_to"] == "manager"
        assert manager_payload["assigned_approver_user_id"] == str(identity["manager_id"])
        assert manager_payload["total_quantity"] == "1"
        assert "hr_admin_user_ids" not in manager_payload
        assert "hr_reviewer_user_ids" not in manager_payload
        assert "@" not in str(manager_payload)
        hr_payload = first[identity["hr_request"]]["payload"]
        assert hr_payload["hr_admin_user_ids"] == [str(identity["active_id"])]
        assert str(identity["inactive_id"]) not in hr_payload["hr_admin_user_ids"]
        assert (
            first[identity["waiting"]]["key"]
            == f"leave_approval_reminder:{identity['waiting']}:2026-11-08"
        )

        execute_command(
            ["approval-reminders", "--on", LATER_DUE.isoformat()],
            session_factory=factory,
        )
        second = {row["request_id"]: row for row in _rows(postgres_engine, identity["job_codes"])}
        assert set(second) == {identity["waiting"], identity["hr_request"], identity["later"]}
        assert (
            second[identity["later"]]["key"]
            == f"leave_approval_reminder:{identity['later']}:2026-11-09"
        )
        # Daily reminders (HR policy effective 1 Sep 2026): a request that is still pending
        # gets one reminder per daily run, keyed by that run's date; never two the same day.
        assert (
            second[identity["waiting"]]["key"]
            == f"leave_approval_reminder:{identity['waiting']}:2026-11-09"
        )
        assert [
            row["key"]
            for row in _rows(postgres_engine, identity["job_codes"])
            if row["request_id"] == identity["waiting"]
        ] == [
            f"leave_approval_reminder:{identity['waiting']}:2026-11-08",
            f"leave_approval_reminder:{identity['waiting']}:2026-11-09",
        ]

        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            request = session.get(nc_leave_request, identity["waiting"])
            request.status = "approved"
            reviewer = session.get(nc_user, identity["active_id"])
            reviewer.accessLevel = 1
            held = _request(
                session,
                session.get(nc_EmployeeDetails, identity["job_codes"][1]),
                identity["policy_ids"][0],
                status="pending",
                submitted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
                routed_to="hr",
                approver=None,
            )
            held_id = held.leave_request_code
            session.commit()
        finally:
            session.close()
        identity["request_ids"] = (*identity["request_ids"], held_id)
        _scope_reminders(monkeypatch, identity["request_ids"])
        execute_command(
            ["approval-reminders", "--on", LATER_DUE.isoformat()],
            session_factory=factory,
        )
        while_inactive = _rows(postgres_engine, identity["job_codes"])
        assert held_id not in {row["request_id"] for row in while_inactive}
        # waiting and hr_request: 8 and 9 November; later: 9 November. The same-day rerun
        # adds nothing, the approved request is excluded and the HR route without an active
        # HR Admin is left for a later run.
        assert len(while_inactive) == 5

        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            reviewer = session.get(nc_user, identity["active_id"])
            reviewer.accessLevel = 5
            stored = session.get(nc_leave_request, identity["waiting"])
            assert stored.status == "approved"
            session.commit()
        finally:
            session.close()
        execute_command(
            ["approval-reminders", "--on", LATER_DUE.isoformat()],
            session_factory=factory,
        )
        final = {row["request_id"]: row for row in _rows(postgres_engine, identity["job_codes"])}
        assert held_id in final
        assert final[held_id]["payload"]["hr_admin_user_ids"] == [str(identity["active_id"])]
        assert len(final) == 4
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            still_pending = session.get(nc_leave_request, identity["hr_request"])
            assert still_pending.status == "pending"
        finally:
            session.close()
    finally:
        _delete(postgres_engine, identity)


def test_obsolete_reminder_is_processed_without_a_notification(postgres_engine):
    _prepare(postgres_engine)

    def build(session):
        policy = _policy(
            session,
            year=2026,
            effective_to=None,
            lead_days=None,
            reminder_days=7,
        )
        manager = _user(session)
        employee = _employee(session)
        pending = _request(
            session,
            employee,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            routed_to="manager",
            approver=manager.user_id,
        )
        rejected = _request(
            session,
            employee,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            routed_to="manager",
            approver=manager.user_id,
        )
        cancelled = _request(
            session,
            employee,
            policy.leave_policy_id,
            status="pending",
            submitted_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            routed_to="manager",
            approver=manager.user_id,
        )
        return {
            "policy_ids": (policy.leave_policy_id,),
            "job_codes": (employee.job_code,),
            "user_ids": (employee.user_id, manager.user_id),
            "request_ids": (
                pending.leave_request_code,
                rejected.leave_request_code,
                cancelled.leave_request_code,
            ),
            "reviewer_ids": (),
            "pending": pending.leave_request_code,
            "rejected": rejected.leave_request_code,
            "cancelled": cancelled.leave_request_code,
            "manager_id": manager.user_id,
        }

    identity = _commit_seed(postgres_engine, build)
    try:
        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            reminders = plan_approval_reminders(session, DUE_DAY)
            ours = [
                item
                for item in reminders
                if item.leave_request_code in identity["request_ids"]
            ]
            assert len(ours) == 3
            for item in ours:
                assert insert_approval_reminder(session, item) == "posted"
            session.commit()
        finally:
            session.close()

        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            session.get(nc_leave_request, identity["rejected"]).status = "rejected"
            session.get(nc_leave_request, identity["cancelled"]).status = "cancelled"
            pending_row = session.scalars(
                select(nc_leave_outbox).where(
                    nc_leave_outbox.leave_request_code == identity["pending"]
                )
            ).one()
            pending_row.status = "processing"
            pending_row.attempt_count = 1
            session.commit()
            pending_outbox = pending_row.outbox_id
        finally:
            session.close()

        session = _maker(postgres_engine)()
        try:
            _require_scratch(session)
            def _forbid_pending(messages):
                raise AssertionError("email sender was called")

            outcome = deliver_claimed(
                session,
                pending_outbox,
                now=datetime(2026, 11, 8, tzinfo=timezone.utc),
                email_sender=_forbid_pending,
            )
            session.commit()
        finally:
            session.close()
        assert outcome.status == "processed"
        assert outcome.notification_count == 1
        assert outcome.email_status == "skipped"

        for request_id, status_name in (
            (identity["rejected"], "rejected"),
            (identity["cancelled"], "cancelled"),
        ):
            session = _maker(postgres_engine)()
            try:
                _require_scratch(session)
                row = session.scalars(
                    select(nc_leave_outbox).where(
                        nc_leave_outbox.leave_request_code == request_id
                    )
                ).one()
                assert session.get(nc_leave_request, request_id).status == status_name
                row.status = "processing"
                row.attempt_count = 1
                outbox_id = row.outbox_id
                session.commit()
            finally:
                session.close()
            session = _maker(postgres_engine)()
            try:
                _require_scratch(session)

                def _forbid(messages):
                    raise AssertionError("obsolete reminder sent email")

                outcome = deliver_claimed(
                    session,
                    outbox_id,
                    now=datetime(2026, 11, 8, tzinfo=timezone.utc),
                    email_sender=_forbid,
                )
                session.commit()
            finally:
                session.close()
            assert outcome.status == "processed"
            assert outcome.notification_count == 0
            assert outcome.email_status == "skipped"
            session = _maker(postgres_engine)()
            try:
                _require_scratch(session)
                notices = session.scalars(
                    select(nc_notification).where(nc_notification.outbox_id == outbox_id)
                ).all()
                assert notices == []
            finally:
                session.close()
    finally:
        _delete(postgres_engine, identity)
