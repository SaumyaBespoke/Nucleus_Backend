"""PostgreSQL checks for confirmed leave cancellation and decisions.

The connection comes only from PAYROLL_VALIDATION_DATABASE_URL. These tests
refuse every other database name, including the application database.
"""

import os
import threading
import uuid
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.ai.confirmation import ConfirmationInvalid, execute_confirmation
from services.ai.leave.mutations import (
    APPROVE_ASSIGNED_LEAVE,
    APPROVE_HR_LEAVE,
    CANCEL_OWN_LEAVE,
    REJECT_ASSIGNED_LEAVE,
    REJECT_HR_LEAVE,
)
from services.leave.decision_service import DecisionConflict, DecisionForbidden
from services.leave.request_service import RequestConflict, RequestForbidden
from tests.test_ai_confirmation_postgres import (
    _OwnedRows,
    _confirmation_state,
    _insert_confirmation,
)


ALLOWED_DATABASE = "nucleus_payroll_validation"


def _database_name(url: str) -> str:
    return urlparse(url).path.lstrip("/").split("/")[0]


@pytest.fixture(scope="module")
def database():
    url = os.environ.get("PAYROLL_VALIDATION_DATABASE_URL", "").strip()
    if _database_name(url) != ALLOWED_DATABASE:
        pytest.fail(
            "PAYROLL_VALIDATION_DATABASE_URL must name nucleus_payroll_validation.",
            pytrace=False,
        )
    engine = create_engine(url, pool_size=5, max_overflow=0)
    with engine.connect() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
    if current != ALLOWED_DATABASE:
        engine.dispose()
        pytest.fail(
            "PostgreSQL connection is not nucleus_payroll_validation.",
            pytrace=False,
        )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield engine, factory
    engine.dispose()


def _spare_code(session, table, column):
    for _ in range(20):
        candidate = -1 - int(uuid.uuid4().int % 1_000_000_000)
        taken = session.execute(
            text(f"SELECT 1 FROM {table} WHERE {column} = :code"),
            {"code": candidate},
        ).first()
        if taken is None:
            return candidate
    raise RuntimeError(f"could not choose an unused {column}")


def _insert_member(session, owned):
    member_id = uuid.uuid4()
    session.execute(
        text(
            'INSERT INTO nc_user (user_id, user_code, "accessLevel", deleted, status) '
            "VALUES (:user_id, :user_code, 1, false, 1)"
        ),
        {
            "user_id": member_id,
            "user_code": _spare_code(session, "nc_user", "user_code"),
        },
    )
    owned.extra_members.append(member_id)
    return member_id


def _insert_employee(session, owned, member_id):
    job_code = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO nc_employee_details ("
            "job_code, employee_code, user_id, deleted, is_disabled, consent_given"
            ") VALUES (:job_code, :employee_code, :user_id, false, false, false)"
        ),
        {
            "job_code": job_code,
            "employee_code": _spare_code(session, "nc_employee_details", "employee_code"),
            "user_id": member_id,
        },
    )
    owned.extra_jobs.append(job_code)
    return job_code


def _policy(session):
    return session.execute(
        text(
            "SELECT leave_type_id, leave_policy_id FROM nc_leave_type "
            "WHERE type_code = 'EL' LIMIT 1"
        )
    ).one()


def _seed_header(
    factory,
    owned,
    *,
    job_code,
    member_id,
    approver_id,
    status="pending",
    leave_date="2026-12-30",  # a future 2026 working day (was 23 Nov, now past)
):
    session = factory()
    try:
        policy = _policy(session)
        request_id = uuid.uuid4()
        day_id = uuid.uuid4()
        session.execute(
            text(
                "INSERT INTO nc_leave_request ("
                "leave_request_code, job_code, leave_policy_id, leave_type_id, type_code, "
                "leave_year, status, is_retroactive, retroactive_window_days, is_hr_exception, "
                "routed_to, assigned_approver_user_id, submitted_by_user_id, start_date, "
                "end_date, total_quantity, reservation_cycle"
                ") VALUES ("
                ":request_id, :job_code, :policy_id, :leave_type_id, 'EL', 2026, :status, "
                "false, 7, false, 'manager', :approver_id, :member_id, "
                "CAST(:leave_date AS date), CAST(:leave_date AS date), 0.5000, 1)"
            ),
            {
                "request_id": request_id,
                "job_code": job_code,
                "policy_id": policy.leave_policy_id,
                "leave_type_id": policy.leave_type_id,
                "status": status,
                "approver_id": approver_id,
                "member_id": member_id,
                "leave_date": leave_date,
            },
        )
        session.execute(
            text(
                "INSERT INTO nc_leave_request_day ("
                "leave_request_day_id, leave_request_code, job_code, leave_date, "
                '"session", quantity, blocks_calendar'
                ") VALUES ("
                ":day_id, :request_id, :job_code, CAST(:leave_date AS date), "
                "'first_half', 0.5000, true)"
            ),
            {
                "day_id": day_id,
                "request_id": request_id,
                "job_code": job_code,
                "leave_date": leave_date,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    return request_id, day_id


def _seed_reserved(
    factory, owned, *, job_code, member_id, approver_id,
    routed_to="manager", leave_date="2026-11-23",
):
    session = factory()
    try:
        policy = _policy(session)
        balance_id = uuid.uuid4()
        session.execute(
            text(
                "INSERT INTO nc_leave_balance ("
                "leave_balance_id, job_code, leave_type_id, type_code, leave_year, "
                "credited_quantity, reserved_quantity"
                ") VALUES (:balance_id, :job_code, :leave_type_id, 'EL', 2026, 0.5000, 0.5000) "
                "ON CONFLICT (job_code, type_code, leave_year) DO UPDATE SET "
                "credited_quantity = nc_leave_balance.credited_quantity + 0.5000, "
                "reserved_quantity = nc_leave_balance.reserved_quantity + 0.5000"
            ),
            {
                "balance_id": balance_id,
                "job_code": job_code,
                "leave_type_id": policy.leave_type_id,
            },
        )
        balance_id = session.execute(
            text(
                "SELECT leave_balance_id FROM nc_leave_balance "
                "WHERE job_code = :job_code AND type_code = 'EL' AND leave_year = 2026"
            ),
            {"job_code": job_code},
        ).scalar_one()
        bucket_id = uuid.uuid4()
        session.execute(
            text(
                "INSERT INTO nc_leave_balance_bucket ("
                "leave_balance_bucket_id, leave_balance_id, job_code, leave_type_id, "
                "type_code, leave_year, source, credit_date, original_quantity, "
                "reserved_quantity, idempotency_key"
                ") VALUES ("
                ":bucket_id, :balance_id, :job_code, :leave_type_id, 'EL', 2026, "
                "'upfront', DATE '2026-01-01', 0.5000, 0.5000, :idempotency_key)"
            ),
            {
                "bucket_id": bucket_id,
                "balance_id": balance_id,
                "job_code": job_code,
                "leave_type_id": policy.leave_type_id,
                "idempotency_key": f"validation-{uuid.uuid4()}",
            },
        )
        request_id = uuid.uuid4()
        day_id = uuid.uuid4()
        session.execute(
            text(
                "INSERT INTO nc_leave_request ("
                "leave_request_code, job_code, leave_policy_id, leave_type_id, type_code, "
                "leave_year, status, is_retroactive, retroactive_window_days, is_hr_exception, "
                "routed_to, assigned_approver_user_id, submitted_by_user_id, start_date, "
                "end_date, total_quantity, reservation_cycle"
                ") VALUES ("
                ":request_id, :job_code, :policy_id, :leave_type_id, 'EL', 2026, 'pending', "
                "false, 7, false, :routed_to, :approver_id, :member_id, "
                "CAST(:leave_date AS date), CAST(:leave_date AS date), 0.5000, 1)"
            ),
            {
                "request_id": request_id,
                "job_code": job_code,
                "policy_id": policy.leave_policy_id,
                "leave_type_id": policy.leave_type_id,
                "approver_id": approver_id,
                "member_id": member_id,
                "routed_to": routed_to,
                "leave_date": leave_date,
            },
        )
        session.execute(
            text(
                "INSERT INTO nc_leave_request_day ("
                "leave_request_day_id, leave_request_code, job_code, leave_date, "
                '"session", quantity, blocks_calendar'
                ") VALUES ("
                ":day_id, :request_id, :job_code, CAST(:leave_date AS date), "
                "'first_half', 0.5000, true)"
            ),
            {
                "day_id": day_id,
                "request_id": request_id,
                "job_code": job_code,
                "leave_date": leave_date,
            },
        )
        session.execute(
            text(
                "INSERT INTO nc_leave_allocation ("
                "leave_allocation_id, leave_request_day_id, leave_balance_bucket_id, "
                "reservation_cycle, quantity"
                ") VALUES (:allocation_id, :day_id, :bucket_id, 1, 0.5000)"
            ),
            {
                "allocation_id": uuid.uuid4(),
                "day_id": day_id,
                "bucket_id": bucket_id,
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    return request_id, day_id


def _status(engine, request_id):
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT status FROM nc_leave_request WHERE leave_request_code = :request_id"),
            {"request_id": request_id},
        ).scalar_one()


def _consume(factory, owned, token):
    session = factory()
    try:
        session.execute(text("SET lock_timeout = '8s'"))
        return execute_confirmation(
            session,
            member_id=owned.member_id,
            token=token,
            conversation_id=owned.conversation_id,
        )
    finally:
        session.close()


def _commit_members(factory, owned, builder):
    session = factory()
    try:
        result = builder(session)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def test_postgres_employee_can_cancel_only_an_eligible_own_request(database):
    engine, factory = database
    with _OwnedRows(factory, employee=True) as owned:
        approver_id, other_id, other_job = _commit_members(
            factory,
            owned,
            lambda session: (
                _insert_member(session, owned),
                _insert_member(session, owned),
                None,
            ),
        )
        other_job = _commit_members(
            factory,
            owned,
            lambda session: _insert_employee(session, owned, other_id),
        )
        foreign_request, foreign_day = _seed_header(
            factory,
            owned,
            job_code=other_job,
            member_id=other_id,
            approver_id=approver_id,
        )
        rejected_request, rejected_day = _seed_header(
            factory,
            owned,
            job_code=owned.job_code,
            member_id=owned.member_id,
            approver_id=approver_id,
            status="rejected",
            leave_date="2026-11-24",
        )
        own_request, own_day = _seed_reserved(
            factory,
            owned,
            job_code=owned.job_code,
            member_id=owned.member_id,
            approver_id=approver_id,
            leave_date="2026-12-29",  # future: past leave cannot be withdrawn (QA TC-032)
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-foreign-cancel",
            {
                "leave_request_code": str(foreign_request),
                "session_ids": [str(foreign_day)],
                "reason": "Plans changed",
            },
            tool_name=CANCEL_OWN_LEAVE,
        )
        with pytest.raises(RequestForbidden):
            _consume(factory, owned, "postgres-foreign-cancel")
        assert _status(engine, foreign_request) == "pending"
        rejected_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-ineligible-cancel",
            {
                "leave_request_code": str(rejected_request),
                "session_ids": [str(rejected_day)],
                "reason": "Plans changed",
            },
            tool_name=CANCEL_OWN_LEAVE,
        )
        with pytest.raises(RequestConflict, match="pending or approved"):
            _consume(factory, owned, "postgres-ineligible-cancel")
        with engine.connect() as connection:
            rejected_state = _confirmation_state(connection, rejected_hash)
        assert rejected_state.status == "pending"
        assert _status(engine, rejected_request) == "rejected"
        _insert_confirmation(
            factory,
            owned,
            "postgres-own-cancel",
            {
                "leave_request_code": str(own_request),
                "session_ids": [str(own_day)],
                "reason": "Plans changed",
            },
            tool_name=CANCEL_OWN_LEAVE,
        )
        cancelled = _consume(factory, owned, "postgres-own-cancel")
        assert cancelled["status"] == "cancelled"
        assert cancelled["actor_kind"] == "employee"
        assert _status(engine, own_request) == "cancelled"
        with pytest.raises(ConfirmationInvalid):
            _consume(factory, owned, "postgres-own-cancel")


def test_postgres_assigned_decisions_and_stale_execution(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        employee_id, employee_job, other_approver = _commit_members(
            factory,
            owned,
            lambda session: (
                _insert_member(session, owned),
                None,
                _insert_member(session, owned),
            ),
        )
        employee_job = _commit_members(
            factory,
            owned,
            lambda session: _insert_employee(session, owned, employee_id),
        )
        unassigned, _day = _seed_header(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=other_approver,
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-unassigned-approve",
            {
                "leave_request_code": str(unassigned),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_ASSIGNED_LEAVE,
        )
        with pytest.raises(DecisionForbidden):
            _consume(factory, owned, "postgres-unassigned-approve")
        _insert_confirmation(
            factory,
            owned,
            "postgres-unassigned-reject",
            {
                "leave_request_code": str(unassigned),
                "decision": "reject",
                "comment": None,
                "reason": "Not covered",
            },
            tool_name=REJECT_ASSIGNED_LEAVE,
        )
        with pytest.raises(DecisionForbidden):
            _consume(factory, owned, "postgres-unassigned-reject")
        assert _status(engine, unassigned) == "pending"

        assigned, _assigned_day = _seed_header(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=owned.member_id,
            leave_date="2026-11-24",
        )
        moved_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-reassigned",
            {
                "leave_request_code": str(assigned),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_ASSIGNED_LEAVE,
        )
        mover = factory()
        try:
            mover.execute(
                text(
                    "UPDATE nc_leave_request SET assigned_approver_user_id = :approver "
                    "WHERE leave_request_code = :request_id"
                ),
                {"approver": other_approver, "request_id": assigned},
            )
            mover.commit()
        finally:
            mover.close()
        with pytest.raises(DecisionForbidden):
            _consume(factory, owned, "postgres-reassigned")
        with engine.connect() as connection:
            moved_state = _confirmation_state(connection, moved_hash)
        assert moved_state.status == "pending"
        assert _status(engine, assigned) == "pending"

        stale, _stale_day = _seed_header(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=owned.member_id,
            leave_date="2026-11-25",
        )
        stale_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-stale-status",
            {
                "leave_request_code": str(stale),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_ASSIGNED_LEAVE,
        )
        marker = factory()
        try:
            marker.execute(
                text(
                    "UPDATE nc_leave_request SET status = 'approved' "
                    "WHERE leave_request_code = :request_id"
                ),
                {"request_id": stale},
            )
            marker.commit()
        finally:
            marker.close()
        with pytest.raises(DecisionConflict, match="no longer pending"):
            _consume(factory, owned, "postgres-stale-status")
        with engine.connect() as connection:
            stale_state = _confirmation_state(connection, stale_hash)
        assert stale_state.status == "pending"
        assert _status(engine, stale) == "approved"

        approval, _approval_day = _seed_reserved(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=owned.member_id,
            leave_date="2026-11-26",
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-approve",
            {
                "leave_request_code": str(approval),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_ASSIGNED_LEAVE,
        )
        approved = _consume(factory, owned, "postgres-approve")
        assert approved["applied"] is True
        assert approved["status"] == "approved"
        assert approved["actor_kind"] == "manager"
        assert _status(engine, approval) == "approved"

        rejection, _rejection_day = _seed_reserved(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=owned.member_id,
            leave_date="2026-11-27",
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-reject",
            {
                "leave_request_code": str(rejection),
                "decision": "reject",
                "comment": None,
                "reason": "Not covered",
            },
            tool_name=REJECT_ASSIGNED_LEAVE,
        )
        rejected = _consume(factory, owned, "postgres-reject")
        assert rejected["applied"] is True
        assert rejected["status"] == "rejected"
        assert _status(engine, rejection) == "rejected"


def test_postgres_concurrent_approval_executes_once(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        employee_id = _commit_members(
            factory, owned, lambda session: _insert_member(session, owned),
        )
        employee_job = _commit_members(
            factory, owned, lambda session: _insert_employee(session, owned, employee_id),
        )
        request_id, _day = _seed_reserved(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=owned.member_id,
        )
        token = "postgres-approve-race"
        _insert_confirmation(
            factory,
            owned,
            token,
            {
                "leave_request_code": str(request_id),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_ASSIGNED_LEAVE,
        )
        barrier = threading.Barrier(2)
        outcomes = []

        def worker():
            worker_session = factory()
            try:
                worker_session.execute(text("SET lock_timeout = '8s'"))
                barrier.wait()
                execute_confirmation(
                    worker_session,
                    member_id=owned.member_id,
                    token=token,
                    conversation_id=owned.conversation_id,
                )
                outcomes.append("ok")
            except ConfirmationInvalid:
                outcomes.append("invalid")
            finally:
                worker_session.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        with pytest.raises(ConfirmationInvalid):
            _consume(factory, owned, token)
        with engine.connect() as connection:
            actions = connection.execute(
                text(
                    "SELECT count(*) FROM nc_leave_request_action "
                    "WHERE leave_request_code = :request_id AND action_type = 'approve'"
                ),
                {"request_id": request_id},
            ).scalar_one()
        assert sorted(outcomes) == ["invalid", "ok"]
        assert actions == 1
        assert _status(engine, request_id) == "approved"


def test_postgres_hr_can_approve_and_reject_only_after_confirmation(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        session = factory()
        try:
            session.execute(
                text('UPDATE nc_user SET "accessLevel" = 5 WHERE user_id = :member_id'),
                {"member_id": owned.member_id},
            )
            employee_id = _insert_member(session, owned)
            session.commit()
            employee_job = _insert_employee(session, owned, employee_id)
            session.commit()
        finally:
            session.close()

        approval_request, _ = _seed_reserved(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=None,
            routed_to="hr",
            leave_date="2026-11-23",
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-hr-approve",
            {
                "leave_request_code": str(approval_request),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_HR_LEAVE,
        )

        # Creating the confirmation must not decide the request.
        assert _status(engine, approval_request) == "pending"

        approved = _consume(factory, owned, "postgres-hr-approve")
        assert approved["applied"] is True
        assert approved["actor_kind"] == "hr"
        assert approved["status"] == "approved"
        assert _status(engine, approval_request) == "approved"

        rejection_request, _ = _seed_reserved(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=None,
            routed_to="hr",
            leave_date="2026-11-24",
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-hr-reject",
            {
                "leave_request_code": str(rejection_request),
                "decision": "reject",
                "comment": None,
                "reason": "Not covered",
            },
            tool_name=REJECT_HR_LEAVE,
        )

        assert _status(engine, rejection_request) == "pending"

        rejected = _consume(factory, owned, "postgres-hr-reject")
        assert rejected["applied"] is True
        assert rejected["actor_kind"] == "hr"
        assert rejected["status"] == "rejected"
        assert _status(engine, rejection_request) == "rejected"


def test_postgres_non_hr_cannot_execute_hr_leave_confirmation(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        session = factory()
        try:
            employee_id = _insert_member(session, owned)
            session.commit()
            employee_job = _insert_employee(session, owned, employee_id)
            session.commit()
        finally:
            session.close()

        request_id, _ = _seed_reserved(
            factory,
            owned,
            job_code=employee_job,
            member_id=employee_id,
            approver_id=owned.member_id,
        )
        _insert_confirmation(
            factory,
            owned,
            "postgres-non-hr-approve",
            {
                "leave_request_code": str(request_id),
                "decision": "approve",
                "comment": None,
                "reason": None,
            },
            tool_name=APPROVE_HR_LEAVE,
        )

        assert _status(engine, request_id) == "pending"
        with pytest.raises(DecisionForbidden):
            _consume(factory, owned, "postgres-non-hr-approve")
        assert _status(engine, request_id) == "pending"
