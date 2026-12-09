"""PostgreSQL checks for single-use confirmations.

The connection comes only from PAYROLL_VALIDATION_DATABASE_URL. The tests
refuse every other database name, including the application database.
"""

import hashlib
import json
import os
import threading
import uuid
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from services.ai.confirmation import (
    PROPOSE_SQL,
    ConfirmationInvalid,
    argument_digest,
    execute_confirmation,
)
from services.ai.leave.mutations import SUBMIT_LEAVE_REQUEST, HANDLERS
from services.leave.request_service import RequestConflict


ALLOWED_DATABASE = "nucleus_payroll_validation"


def _database_name(url: str) -> str:
    return urlparse(url).path.lstrip("/").split("/")[0]


def _validation_url() -> str:
    url = os.environ.get("PAYROLL_VALIDATION_DATABASE_URL", "").strip()
    name = _database_name(url)
    if name != ALLOWED_DATABASE:
        pytest.fail(
            "PAYROLL_VALIDATION_DATABASE_URL must name nucleus_payroll_validation.",
            pytrace=False,
        )
    return url


@pytest.fixture(scope="module")
def database():
    url = _validation_url()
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


def _sequence_state(connection):
    user_code = connection.execute(
        text("SELECT last_value, is_called FROM user_code_seq")
    ).one()
    employee_code = connection.execute(
        text("SELECT last_value, is_called FROM employee_code_seq")
    ).one()
    return user_code, employee_code


def _leave_count(connection, member_id):
    return connection.execute(
        text(
            "SELECT count(*) FROM nc_leave_request "
            "WHERE submitted_by_user_id = :member_id"
        ),
        {"member_id": member_id},
    ).scalar_one()


def _confirmation_state(connection, token_hash):
    return connection.execute(
        text(
            "SELECT status, argument_document IS NULL AS document_cleared, "
            "consumed_at IS NULL AS consumed_at_empty "
            "FROM nc_ai_confirmation WHERE token_hash = :token_hash"
        ),
        {"token_hash": token_hash},
    ).one()


class _OwnedRows:
    def __init__(self, factory, *, employee=False):
        self.factory = factory
        self.employee = employee
        self.member_id = uuid.uuid4()
        self.conversation_id = uuid.uuid4()
        self.job_code = uuid.uuid4() if employee else None
        self.user_code = None
        self.employee_code = None
        self.extra_jobs = []
        self.extra_members = []

    def __enter__(self):
        session = self.factory()
        try:
            for _ in range(20):
                candidate = -1 - int(uuid.uuid4().int % 1_000_000_000)
                taken = session.execute(
                    text("SELECT 1 FROM nc_user WHERE user_code = :user_code"),
                    {"user_code": candidate},
                ).first()
                if taken is None:
                    self.user_code = candidate
                    break
            if self.user_code is None:
                raise RuntimeError("could not choose an unused user code")
            session.execute(
                text(
                    'INSERT INTO nc_user (user_id, user_code, "accessLevel", deleted, status) '
                    "VALUES (:user_id, :user_code, 1, false, 1)"
                ),
                {"user_id": self.member_id, "user_code": self.user_code},
            )
            if self.employee:
                for _ in range(20):
                    candidate = -1 - int(uuid.uuid4().int % 1_000_000_000)
                    taken = session.execute(
                        text(
                            "SELECT 1 FROM nc_employee_details "
                            "WHERE employee_code = :employee_code"
                        ),
                        {"employee_code": candidate},
                    ).first()
                    if taken is None:
                        self.employee_code = candidate
                        break
                if self.employee_code is None:
                    raise RuntimeError("could not choose an unused employee code")
                session.execute(
                    text(
                        "INSERT INTO nc_employee_details ("
                        "job_code, employee_code, user_id, deleted, is_disabled, consent_given"
                        ") VALUES ("
                        ":job_code, :employee_code, :user_id, false, false, false)"
                    ),
                    {
                        "job_code": self.job_code,
                        "employee_code": self.employee_code,
                        "user_id": self.member_id,
                    },
                )
            session.execute(
                text(
                    "INSERT INTO nc_ai_conversation (conversation_id, member_id, created_at) "
                    "VALUES (:conversation_id, :member_id, clock_timestamp())"
                ),
                {
                    "conversation_id": self.conversation_id,
                    "member_id": self.member_id,
                },
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return self

    def __exit__(self, exc_type, exc, traceback):
        session = self.factory()
        try:
            for job_code in [self.job_code, *self.extra_jobs]:
                if job_code is None:
                    continue
                _delete_job(session, job_code)
            for member_id in (self.member_id, *self.extra_members):
                session.execute(
                    text("DELETE FROM nc_ai_confirmation WHERE member_id = :member_id"),
                    {"member_id": member_id},
                )
                session.execute(
                    text(
                        "DELETE FROM nc_ai_message WHERE conversation_id IN ("
                        "SELECT conversation_id FROM nc_ai_conversation WHERE member_id = :member_id)"
                    ),
                    {"member_id": member_id},
                )
                session.execute(
                    text("DELETE FROM nc_ai_conversation WHERE member_id = :member_id"),
                    {"member_id": member_id},
                )
            # Updates applied from chat now notify the employee; those rows reference nc_user.
            for member_id in (self.member_id, *self.extra_members):
                session.execute(
                    text("DELETE FROM nc_notification WHERE recipient_user_id = :member_id"),
                    {"member_id": member_id},
                )
            for member_id in self.extra_members:
                session.execute(
                    text("DELETE FROM nc_user WHERE user_id = :user_id"),
                    {"user_id": member_id},
                )
            session.execute(
                text("DELETE FROM nc_user WHERE user_id = :user_id"),
                {"user_id": self.member_id},
            )
            session.commit()
        finally:
            session.close()


def _delete_job(session, job_code):
    params = {"job_code": job_code}
    session.execute(
        text("DELETE FROM nc_leave_transaction WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text("DELETE FROM nc_leave_outbox WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text(
            "DELETE FROM nc_leave_cancellation_day WHERE leave_cancellation_id IN ("
            "SELECT leave_cancellation_id FROM nc_leave_cancellation "
            "WHERE leave_request_code IN ("
            "SELECT leave_request_code FROM nc_leave_request WHERE job_code = :job_code))"
        ),
        params,
    )
    session.execute(
        text(
            "DELETE FROM nc_leave_cancellation WHERE leave_request_code IN ("
            "SELECT leave_request_code FROM nc_leave_request WHERE job_code = :job_code)"
        ),
        params,
    )
    session.execute(
        text(
            "DELETE FROM nc_leave_allocation WHERE leave_request_day_id IN ("
            "SELECT leave_request_day_id FROM nc_leave_request_day WHERE job_code = :job_code)"
        ),
        params,
    )
    session.execute(
        text(
            "DELETE FROM nc_leave_request_action WHERE leave_request_code IN ("
            "SELECT leave_request_code FROM nc_leave_request WHERE job_code = :job_code)"
        ),
        params,
    )
    session.execute(
        text("DELETE FROM nc_leave_request_day WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text("DELETE FROM nc_leave_request WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text("DELETE FROM nc_leave_accrual_assessment WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text("DELETE FROM nc_leave_balance_bucket WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text("DELETE FROM nc_leave_balance WHERE job_code = :job_code"),
        params,
    )
    session.execute(
        text("DELETE FROM nc_employee_details WHERE job_code = :job_code"),
        params,
    )


def _insert_confirmation(
    factory,
    owned,
    token,
    document,
    *,
    expired=False,
    argument_hash=None,
    tool_name=SUBMIT_LEAVE_REQUEST,
):
    token_hash = hashlib.sha256(token.encode("utf-8")).digest()
    digest = argument_digest(document) if argument_hash is None else argument_hash
    created = "clock_timestamp() - interval '10 minutes'" if expired else "clock_timestamp()"
    expires = (
        "clock_timestamp() - interval '5 minutes'"
        if expired
        else "clock_timestamp() + interval '300 seconds'"
    )
    session = factory()
    try:
        session.execute(
            text(
                "INSERT INTO nc_ai_confirmation ("
                "confirmation_id, token_hash, member_id, conversation_id, tool_name, "
                "argument_hash, argument_document, created_at, expires_at, status, consumed_at"
                ") VALUES ("
                ":confirmation_id, :token_hash, :member_id, :conversation_id, :tool_name, "
                ":argument_hash, CAST(:argument_document AS jsonb), "
                f"{created}, {expires}, 'pending', NULL)"
            ),
            {
                "confirmation_id": uuid.uuid4(),
                "token_hash": token_hash,
                "member_id": owned.member_id,
                "conversation_id": owned.conversation_id,
                "tool_name": tool_name,
                "argument_hash": digest,
                "argument_document": json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
            },
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    return token_hash


def _document():
    return {
        "type_code": "EL",
        "start_date": "2026-05-04",
        "end_date": "2026-05-04",
        "portion": "full",
        "reason": "Family event",
    }


def test_concurrent_consume_succeeds_once_and_replay_fails(database):
    engine, factory = database
    calls = []

    def succeed(session, member_id, arguments):
        calls.append(member_id)
        # Any shape execute_confirmation accepts; this test is about single use.
        return {"hr_action": "employee_updated", "summary": "Race test result", "details": {}}

    original = HANDLERS[SUBMIT_LEAVE_REQUEST]
    HANDLERS[SUBMIT_LEAVE_REQUEST] = succeed
    token = "postgres-race-token"
    try:
        with _OwnedRows(factory) as owned:
            with engine.connect() as connection:
                before_sequence = _sequence_state(connection)
            token_hash = _insert_confirmation(factory, owned, token, _document())
            barrier = threading.Barrier(2)
            outcomes = []

            def worker():
                session = factory()
                try:
                    session.execute(text("SET lock_timeout = '8s'"))
                    barrier.wait()
                    execute_confirmation(
                        session,
                        member_id=owned.member_id,
                        token=token,
                        conversation_id=owned.conversation_id,
                    )
                    outcomes.append("ok")
                except ConfirmationInvalid:
                    outcomes.append("invalid")
                finally:
                    session.close()

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            replay = factory()
            try:
                with pytest.raises(ConfirmationInvalid):
                    execute_confirmation(
                        replay,
                        member_id=owned.member_id,
                        token=token,
                        conversation_id=owned.conversation_id,
                    )
            finally:
                replay.close()
            with engine.connect() as connection:
                state = _confirmation_state(connection, token_hash)
                after_sequence = _sequence_state(connection)
            assert sorted(outcomes) == ["invalid", "ok"]
            assert calls == [owned.member_id]
            assert state.status == "consumed"
            assert state.document_cleared is True
            assert state.consumed_at_empty is False
            assert after_sequence == before_sequence
    finally:
        HANDLERS[SUBMIT_LEAVE_REQUEST] = original


def test_leave_failure_rolls_back_claim_and_leave_rows(database):
    engine, factory = database
    token = "postgres-domain-token"
    with engine.connect() as connection:
        leave_date = connection.execute(
            text(
                "SELECT current_date + ((8 - extract(isodow FROM current_date)::int) % 7)"
            )
        ).scalar_one()
    document = _document()
    document["start_date"] = leave_date.isoformat()
    document["end_date"] = leave_date.isoformat()
    with _OwnedRows(factory, employee=True) as owned:
        token_hash = _insert_confirmation(factory, owned, token, document)
        with engine.connect() as connection:
            before_leave = _leave_count(connection, owned.member_id)
            before_sequence = _sequence_state(connection)
        session = factory()
        try:
            with pytest.raises(RequestConflict, match="leave balance does not exist"):
                execute_confirmation(
                    session,
                    member_id=owned.member_id,
                    token=token,
                    conversation_id=owned.conversation_id,
                )
        finally:
            session.close()
        with engine.connect() as connection:
            state = _confirmation_state(connection, token_hash)
            after_leave = _leave_count(connection, owned.member_id)
            after_days = connection.execute(
                text(
                    "SELECT count(*) FROM nc_leave_request_day WHERE job_code = :job_code"
                ),
                {"job_code": owned.job_code},
            ).scalar_one()
            after_sequence = _sequence_state(connection)
        assert state.status == "pending"
        assert state.document_cleared is False
        assert state.consumed_at_empty is True
        assert after_leave == before_leave == 0
        assert after_days == 0
        assert after_sequence == before_sequence


def test_expired_confirmation_cannot_be_consumed(database):
    engine, factory = database
    token = "postgres-expired-token"
    calls = {"count": 0}

    def fail_if_called(session, member_id, arguments):
        calls["count"] += 1
        raise AssertionError("expired confirmation executed")

    original = HANDLERS[SUBMIT_LEAVE_REQUEST]
    HANDLERS[SUBMIT_LEAVE_REQUEST] = fail_if_called
    try:
        with _OwnedRows(factory) as owned:
            token_hash = _insert_confirmation(factory, owned, token, _document(), expired=True)
            session = factory()
            try:
                with pytest.raises(ConfirmationInvalid):
                    execute_confirmation(
                        session,
                        member_id=owned.member_id,
                        token=token,
                        conversation_id=owned.conversation_id,
                    )
            finally:
                session.close()
            with engine.connect() as connection:
                state = _confirmation_state(connection, token_hash)
            assert calls["count"] == 0
            assert state.status == "pending"
            assert state.document_cleared is False
    finally:
        HANDLERS[SUBMIT_LEAVE_REQUEST] = original


def test_jsonb_hash_and_storage_constraints(database):
    engine, factory = database
    token = "postgres-hash-token"
    document = {
        "z": 1,
        "nested": {"b": None, "a": True},
        "label": "café",
        "items": [2, "EL"],
        "reason": None,
    }
    calls = {"count": 0}

    def fail_if_called(session, member_id, arguments):
        calls["count"] += 1
        raise AssertionError("tampered confirmation executed")

    original = HANDLERS[SUBMIT_LEAVE_REQUEST]
    HANDLERS[SUBMIT_LEAVE_REQUEST] = fail_if_called
    try:
        with _OwnedRows(factory) as owned:
            with engine.connect() as connection:
                before_sequence = _sequence_state(connection)
            token_hash = _insert_confirmation(factory, owned, token, document)
            with engine.connect() as connection:
                stored = connection.execute(
                    text(
                        "SELECT argument_document FROM nc_ai_confirmation "
                        "WHERE token_hash = :token_hash"
                    ),
                    {"token_hash": token_hash},
                ).scalar_one()
                stored_hash = connection.execute(
                    text(
                        "SELECT argument_hash FROM nc_ai_confirmation "
                        "WHERE token_hash = :token_hash"
                    ),
                    {"token_hash": token_hash},
                ).scalar_one()
            assert argument_digest(stored) == bytes(stored_hash)
            session = factory()
            try:
                session.execute(
                    text(
                        "UPDATE nc_ai_confirmation SET argument_hash = :argument_hash "
                        "WHERE token_hash = :token_hash"
                    ),
                    {"argument_hash": b"\x00" * 32, "token_hash": token_hash},
                )
                with pytest.raises(ConfirmationInvalid):
                    execute_confirmation(
                        session,
                        member_id=owned.member_id,
                        token=token,
                        conversation_id=owned.conversation_id,
                    )
            finally:
                session.close()
            with engine.connect() as connection:
                state = _confirmation_state(connection, token_hash)
                proposal = connection.execute(
                    text(PROPOSE_SQL),
                    {
                        "confirmation_id": uuid.uuid4(),
                        "token_hash": os.urandom(32),
                        "member_id": owned.member_id,
                        "conversation_id": owned.conversation_id,
                        "tool_name": SUBMIT_LEAVE_REQUEST,
                        "argument_hash": argument_digest(document),
                        "argument_document": json.dumps(
                            document,
                            sort_keys=True,
                            separators=(",", ":"),
                            ensure_ascii=False,
                        ),
                    },
                ).mappings().one()
                connection.rollback()
            assert calls["count"] == 0
            assert state.status == "pending"
            assert state.document_cleared is False
            assert proposal["expires_at"] is not None
            blocked = engine.connect()
            blocked_transaction = blocked.begin()
            try:
                with pytest.raises(IntegrityError):
                    blocked.execute(
                        text(
                            "INSERT INTO nc_ai_confirmation ("
                            "confirmation_id, token_hash, member_id, conversation_id, tool_name, "
                            "argument_hash, argument_document, created_at, expires_at, status, consumed_at"
                            ") VALUES ("
                            ":confirmation_id, :token_hash, :member_id, :conversation_id, :tool_name, "
                            ":argument_hash, NULL, clock_timestamp(), "
                            "clock_timestamp() + interval '300 seconds', 'pending', NULL)"
                        ),
                        {
                            "confirmation_id": uuid.uuid4(),
                            "token_hash": os.urandom(32),
                            "member_id": owned.member_id,
                            "conversation_id": owned.conversation_id,
                            "tool_name": SUBMIT_LEAVE_REQUEST,
                            "argument_hash": os.urandom(32),
                        },
                    )
                blocked_transaction.rollback()
            finally:
                blocked.close()
            with engine.connect() as connection:
                after_sequence = _sequence_state(connection)
            assert after_sequence == before_sequence
    finally:
        HANDLERS[SUBMIT_LEAVE_REQUEST] = original
