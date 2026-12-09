"""PostgreSQL checks for confirmed Employee Details updates.

The connection comes only from PAYROLL_VALIDATION_DATABASE_URL. These tests
refuse every other database name, including the application database.
"""

import os
import threading
import uuid
from urllib.parse import urlparse

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.ai.confirmation import ConfirmationInvalid, execute_confirmation
from services.ai.employee.mutations import (
    SET_JOINING_DATE,
    SET_LAST_WORKING_DATE,
    SET_REPORTING_MANAGER,
)
from services.leave.policy_service import PolicyError, PolicyForbidden, PolicyNotFound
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


def _insert_member(session, owned, *, access_level=1, deleted=False):
    member_id = uuid.uuid4()
    session.execute(
        text(
            'INSERT INTO nc_user (user_id, user_code, "accessLevel", deleted, status) '
            "VALUES (:user_id, :user_code, :access_level, :deleted, 1)"
        ),
        {
            "user_id": member_id,
            "user_code": _spare_code(session, "nc_user", "user_code"),
            "access_level": access_level,
            "deleted": deleted,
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


def _conversation(session, member_id):
    conversation_id = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO nc_ai_conversation (conversation_id, member_id, created_at) "
            "VALUES (:conversation_id, :member_id, clock_timestamp())"
        ),
        {"conversation_id": conversation_id, "member_id": member_id},
    )
    return conversation_id


def _employment(engine, job_code):
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT date_of_joining, last_working_date, reporting_manager_user_id "
                "FROM nc_employee_details WHERE job_code = :job_code"
            ),
            {"job_code": job_code},
        ).one()
    return row.date_of_joining, row.last_working_date, row.reporting_manager_user_id


def _consume(factory, member_id, conversation_id, token):
    session = factory()
    try:
        session.execute(text("SET lock_timeout = '8s'"))
        return execute_confirmation(
            session,
            member_id=member_id,
            token=token,
            conversation_id=conversation_id,
        )
    finally:
        session.close()


def test_postgres_hr_can_update_each_employment_field(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        session = factory()
        try:
            session.execute(
                text('UPDATE nc_user SET "accessLevel" = 5 WHERE user_id = :user_id'),
                {"user_id": owned.member_id},
            )
            employee_id = _insert_member(session, owned)
            job_code = _insert_employee(session, owned, employee_id)
            manager_id = _insert_member(session, owned)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        _insert_confirmation(
            factory,
            owned,
            "postgres-joining",
            {"job_code": str(job_code), "date_of_joining": "2026-02-01", "expected_current": None},
            tool_name=SET_JOINING_DATE,
        )
        joined = _consume(factory, owned.member_id, owned.conversation_id, "postgres-joining")
        assert joined["date_of_joining"].isoformat() == "2026-02-01"
        assert _employment(engine, job_code)[0].isoformat() == "2026-02-01"

        _insert_confirmation(
            factory,
            owned,
            "postgres-last-working",
            {"job_code": str(job_code), "last_working_date": "2026-11-30", "expected_current": None},
            tool_name=SET_LAST_WORKING_DATE,
        )
        finished = _consume(
            factory, owned.member_id, owned.conversation_id, "postgres-last-working",
        )
        assert finished["last_working_date"].isoformat() == "2026-11-30"
        assert finished["date_of_joining"].isoformat() == "2026-02-01"

        _insert_confirmation(
            factory,
            owned,
            "postgres-manager",
            {
                "job_code": str(job_code),
                "reporting_manager_user_id": str(manager_id),
                "expected_current": None,
            },
            tool_name=SET_REPORTING_MANAGER,
        )
        assigned = _consume(factory, owned.member_id, owned.conversation_id, "postgres-manager")
        assert assigned["reporting_manager_user_id"] == manager_id
        assert assigned["last_working_date"].isoformat() == "2026-11-30"
        joining, last_working, manager = _employment(engine, job_code)
        assert joining.isoformat() == "2026-02-01"
        assert last_working.isoformat() == "2026-11-30"
        assert manager == manager_id


def test_postgres_employment_denials_do_not_change_the_employee(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        session = factory()
        try:
            session.execute(
                text('UPDATE nc_user SET "accessLevel" = 5 WHERE user_id = :user_id'),
                {"user_id": owned.member_id},
            )
            employee_id = _insert_member(session, owned)
            job_code = _insert_employee(session, owned, employee_id)
            other_employee = _insert_member(session, owned)
            other_job = _insert_employee(session, owned, other_employee)
            manager_user = _insert_member(session, owned, access_level=1)
            org_admin = _insert_member(session, owned, access_level=3)
            payroll_admin = _insert_member(session, owned, access_level=4)
            inactive = _insert_member(session, owned, access_level=5, deleted=True)
            session.execute(
                text(
                    "UPDATE nc_employee_details SET reporting_manager_user_id = :manager "
                    "WHERE job_code = :job_code"
                ),
                {"manager": manager_user, "job_code": job_code},
            )
            actors = {}
            for member_id in (manager_user, org_admin, payroll_admin, inactive, owned.member_id):
                actors[member_id] = _conversation(session, member_id)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

        for member_id, label in (
            (manager_user, "manager"),
            (org_admin, "org-admin"),
            (payroll_admin, "payroll-admin"),
        ):
            token = f"postgres-deny-{label}"
            _insert_confirmation(
                factory,
                type("Actor", (), {"member_id": member_id, "conversation_id": actors[member_id]})(),
                token,
                {"job_code": str(job_code), "date_of_joining": "2024-01-01", "expected_current": None},
                tool_name=SET_JOINING_DATE,
            )
            with pytest.raises(PolicyForbidden):
                _consume(factory, member_id, actors[member_id], token)
            assert _employment(engine, job_code)[0] is None

        inactive_token = "postgres-inactive-hr"
        _insert_confirmation(
            factory,
            type("Actor", (), {
                "member_id": inactive,
                "conversation_id": actors[inactive],
            })(),
            inactive_token,
            {"job_code": str(job_code), "date_of_joining": "2024-01-01", "expected_current": None},
            tool_name=SET_JOINING_DATE,
        )
        with pytest.raises(HTTPException) as inactive_error:
            _consume(factory, inactive, actors[inactive], inactive_token)
        assert inactive_error.value.status_code == 401
        assert _employment(engine, job_code)[0] is None

        revoked_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-revoked-hr",
            {"job_code": str(job_code), "date_of_joining": "2026-03-01", "expected_current": None},
            tool_name=SET_JOINING_DATE,
        )
        revoker = factory()
        try:
            revoker.execute(
                text('UPDATE nc_user SET "accessLevel" = 1 WHERE user_id = :user_id'),
                {"user_id": owned.member_id},
            )
            revoker.commit()
        finally:
            revoker.close()
        with pytest.raises(PolicyForbidden):
            _consume(factory, owned.member_id, owned.conversation_id, "postgres-revoked-hr")
        with engine.connect() as connection:
            state = _confirmation_state(connection, revoked_hash)
        assert state.status == "pending"
        assert _employment(engine, job_code)[0] is None
        restorer = factory()
        try:
            restorer.execute(
                text('UPDATE nc_user SET "accessLevel" = 5 WHERE user_id = :user_id'),
                {"user_id": owned.member_id},
            )
            restorer.commit()
        finally:
            restorer.close()

        session = factory()
        try:
            session.execute(
                text(
                    "UPDATE nc_employee_details SET date_of_joining = DATE '2026-06-01' "
                    "WHERE job_code = :job_code"
                ),
                {"job_code": job_code},
            )
            session.commit()
        finally:
            session.close()
        invalid_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-invalid-date",
            {"job_code": str(job_code), "last_working_date": "2026-01-01", "expected_current": None},
            tool_name=SET_LAST_WORKING_DATE,
        )
        with pytest.raises(PolicyError, match="before date_of_joining"):
            _consume(factory, owned.member_id, owned.conversation_id, "postgres-invalid-date")
        with engine.connect() as connection:
            invalid_state = _confirmation_state(connection, invalid_hash)
        joining, last_working, manager = _employment(engine, job_code)
        assert invalid_state.status == "pending"
        assert joining.isoformat() == "2026-06-01"
        assert last_working is None
        assert manager == manager_user

        missing_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-missing-manager",
            {
                "job_code": str(job_code),
                "reporting_manager_user_id": str(uuid.uuid4()),
                "expected_current": str(manager_user),  # the manager the card showed
            },
            tool_name=SET_REPORTING_MANAGER,
        )
        with pytest.raises(PolicyNotFound, match="user does not exist"):
            _consume(factory, owned.member_id, owned.conversation_id, "postgres-missing-manager")
        with engine.connect() as connection:
            missing_state = _confirmation_state(connection, missing_hash)
        assert missing_state.status == "pending"
        assert _employment(engine, job_code)[2] == manager_user

        substituted_hash = _insert_confirmation(
            factory,
            owned,
            "postgres-substituted-employee",
            {"job_code": str(job_code), "date_of_joining": "2026-04-01", "expected_current": None},
            tool_name=SET_JOINING_DATE,
        )
        editor = factory()
        try:
            editor.execute(
                text(
                    "UPDATE nc_ai_confirmation "
                    "SET argument_document = jsonb_set("
                    "argument_document, '{job_code}', to_jsonb(CAST(:job_code AS text))) "
                    "WHERE token_hash = :token_hash"
                ),
                {"job_code": str(other_job), "token_hash": substituted_hash},
            )
            editor.commit()
        finally:
            editor.close()
        with pytest.raises(ConfirmationInvalid):
            _consume(
                factory, owned.member_id, owned.conversation_id, "postgres-substituted-employee",
            )
        assert _employment(engine, job_code)[0].isoformat() == "2026-06-01"
        assert _employment(engine, other_job)[0] is None


def test_postgres_concurrent_joining_date_executes_once(database):
    engine, factory = database
    with _OwnedRows(factory, employee=False) as owned:
        session = factory()
        try:
            session.execute(
                text('UPDATE nc_user SET "accessLevel" = 5 WHERE user_id = :user_id'),
                {"user_id": owned.member_id},
            )
            employee_id = _insert_member(session, owned)
            job_code = _insert_employee(session, owned, employee_id)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        token = "postgres-joining-race"
        _insert_confirmation(
            factory,
            owned,
            token,
            {"job_code": str(job_code), "date_of_joining": "2026-05-04", "expected_current": None},
            tool_name=SET_JOINING_DATE,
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
            _consume(factory, owned.member_id, owned.conversation_id, token)
        assert sorted(outcomes) == ["invalid", "ok"]
        assert _employment(engine, job_code)[0].isoformat() == "2026-05-04"
