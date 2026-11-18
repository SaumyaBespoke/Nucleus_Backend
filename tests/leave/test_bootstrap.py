"""One-time HR reviewer bootstrap.

PostgreSQL tests use ``postgres_db``. That fixture reads ``TEST_DATABASE_URL``
only and checks ``current_database()`` before the test writes. Tests that
refuse the confirmation gate do not open a session.
"""

import getpass
import itertools
import logging
import threading
import time
import uuid

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from models.leave_notification import nc_leave_hr_reviewer
from models.user import nc_user
from services.leave.commands import (
    BootstrapError,
    bootstrap_hr_reviewer,
    main,
    run_bootstrap_command,
)
from services.leave.policy_service import (
    PolicyConflict,
    add_hr_reviewer,
    deactivate_hr_reviewer,
)

_CODES = itertools.count(410000)


class _Closed:
    """A session stand-in that fails if bootstrap touches it."""

    def begin_nested(self):
        raise AssertionError("bootstrap opened a transaction")


class _CommandSession:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def db(postgres_db):
    current = postgres_db.execute(text("SELECT current_database()")).scalar_one()
    assert current == "nucleus_alembic_scratch"
    connection = postgres_db.connection()
    nc_leave_hr_reviewer.__table__.create(connection, checkfirst=True)
    schemas = postgres_db.execute(
        text(
            "SELECT n.nspname FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = 'nc_leave_hr_reviewer'"
        )
    ).scalars().all()
    assert schemas == ["leave_ledger_it"]
    return postgres_db


def _confirm(monkeypatch) -> None:
    monkeypatch.setenv("LEAVE_HR_BOOTSTRAP_CONFIRM", "yes")


def _user(session, *, access_level: int = 1, deleted: bool | None = False) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=access_level,
        status=1,
        deleted=deleted,
    )
    session.add(user)
    session.flush()
    return user


def _reviewer(session, user: nc_user, *, active: bool) -> None:
    session.add(
        nc_leave_hr_reviewer(
            user_id=user.user_id,
            is_active=active,
            created_by=user.user_id,
        )
    )
    session.flush()


def _rows(session) -> list[nc_leave_hr_reviewer]:
    return list(
        session.scalars(
            select(nc_leave_hr_reviewer).order_by(nc_leave_hr_reviewer.user_id)
        ).all()
    )


def test_missing_confirmation_gate_does_not_open_a_database(monkeypatch):
    monkeypatch.delenv("LEAVE_HR_BOOTSTRAP_CONFIRM", raising=False)

    def opened():
        raise AssertionError("bootstrap opened a database")

    monkeypatch.setattr(
        "services.leave.commands._application_session",
        opened,
    )
    with pytest.raises(SystemExit, match="LEAVE_HR_BOOTSTRAP_CONFIRM must be yes") as caught:
        main(["bootstrap-hr-reviewer", "--user-id", str(uuid.uuid4())])

    assert str(caught.value) == "LEAVE_HR_BOOTSTRAP_CONFIRM must be yes"
    with pytest.raises(BootstrapError, match="LEAVE_HR_BOOTSTRAP_CONFIRM must be yes"):
        bootstrap_hr_reviewer(_Closed(), uuid.uuid4())


def test_disabled_confirmation_gate_is_refused(monkeypatch, capsys):
    def opened():
        raise AssertionError("bootstrap opened a database")

    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://reviewer:secret-pass@127.0.0.1:5432/planned_db",
    )
    monkeypatch.setattr(
        "services.leave.commands._application_session",
        opened,
    )
    for value in ("no", "YES", " yes", ""):
        monkeypatch.setenv("LEAVE_HR_BOOTSTRAP_CONFIRM", value)
        with pytest.raises(SystemExit, match="must be yes") as caught:
            main(["bootstrap-hr-reviewer", "--user-id", str(uuid.uuid4())])
        assert str(caught.value) == "LEAVE_HR_BOOTSTRAP_CONFIRM must be yes"
        with pytest.raises(BootstrapError, match="must be yes") as refused:
            run_bootstrap_command(uuid.uuid4(), session_factory=opened)
        assert str(refused.value) == "LEAVE_HR_BOOTSTRAP_CONFIRM must be yes"
        captured = capsys.readouterr()
        assert "target database:" not in captured.out
        assert "secret-pass" not in captured.out
        assert "secret-pass" not in str(caught.value)


def test_missing_user_identifier_is_refused(monkeypatch, capsys):
    _confirm(monkeypatch)
    with pytest.raises(SystemExit) as caught:
        main(["bootstrap-hr-reviewer"])
    assert caught.value.code == 2
    assert "user-id" in capsys.readouterr().err
    with pytest.raises(BootstrapError, match="user_id is required"):
        bootstrap_hr_reviewer(_Closed(), None)


def test_unknown_user_is_refused(db, monkeypatch):
    _confirm(monkeypatch)
    deleted = _user(db, deleted=True)
    unmarked = _user(db)
    unmarked.deleted = None
    db.flush()
    db.expire(unmarked)

    with pytest.raises(BootstrapError, match="user does not exist"):
        bootstrap_hr_reviewer(db, uuid.uuid4())
    with pytest.raises(BootstrapError, match="user is not eligible"):
        bootstrap_hr_reviewer(db, deleted.user_id)
    with pytest.raises(BootstrapError, match="user is not eligible"):
        bootstrap_hr_reviewer(db, unmarked.user_id)

    assert _rows(db) == []


def test_valid_initial_reviewer_is_created(db, monkeypatch):
    _confirm(monkeypatch)
    user = _user(db, access_level=3)

    created = bootstrap_hr_reviewer(db, user.user_id)
    row = db.get(nc_leave_hr_reviewer, user.user_id)
    db.refresh(row)

    assert created == user.user_id
    assert user.accessLevel == 3
    assert row.is_active is True
    assert row.created_by is None
    assert row.created_at is not None
    assert len(_rows(db)) == 1


def test_bootstrap_refuses_when_an_active_reviewer_exists(db, monkeypatch):
    _confirm(monkeypatch)
    existing = _user(db, access_level=1)
    _reviewer(db, existing, active=True)
    candidate = _user(db, access_level=3)

    with pytest.raises(BootstrapError, match="already completed"):
        bootstrap_hr_reviewer(db, candidate.user_id)

    rows = _rows(db)
    assert [row.user_id for row in rows] == [existing.user_id]
    assert rows[0].is_active is True
    assert rows[0].created_by == existing.user_id


def test_bootstrap_does_not_change_an_inactive_reviewer_row(db, monkeypatch):
    _confirm(monkeypatch)
    existing = _user(db)
    _reviewer(db, existing, active=False)
    candidate = _user(db, access_level=3)

    with pytest.raises(BootstrapError, match="already completed"):
        bootstrap_hr_reviewer(db, candidate.user_id)

    rows = _rows(db)
    assert [row.user_id for row in rows] == [existing.user_id]
    assert rows[0].is_active is False
    assert rows[0].created_by == existing.user_id


def test_repeated_execution_does_not_create_another_row(db, monkeypatch):
    _confirm(monkeypatch)
    user = _user(db, access_level=3)
    other = _user(db)
    bootstrap_hr_reviewer(db, user.user_id)

    with pytest.raises(BootstrapError, match="already completed"):
        bootstrap_hr_reviewer(db, user.user_id)
    with pytest.raises(BootstrapError, match="already completed"):
        bootstrap_hr_reviewer(db, other.user_id)

    rows = _rows(db)
    assert [row.user_id for row in rows] == [user.user_id]
    assert rows[0].is_active is True
    assert rows[0].created_by is None


def test_failure_rolls_back_the_savepoint(db, monkeypatch):
    _confirm(monkeypatch)
    user = _user(db)
    real_flush = db.flush

    def fail(*args, **kwargs):
        pending = [obj for obj in db.new if isinstance(obj, nc_leave_hr_reviewer)]
        real_flush(*args, **kwargs)
        if pending:
            raise RuntimeError("forced failure")

    monkeypatch.setattr(db, "flush", fail)
    with pytest.raises(RuntimeError, match="forced failure"):
        bootstrap_hr_reviewer(db, user.user_id)
    monkeypatch.setattr(db, "flush", real_flush)
    db.expire_all()

    assert db.scalar(select(func.count()).select_from(nc_leave_hr_reviewer)) == 0
    assert db.get(nc_user, user.user_id).user_id == user.user_id


def test_database_name_is_confirmed_before_a_session(monkeypatch, capsys):
    _confirm(monkeypatch)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://reviewer:secret-pass@127.0.0.1:5432/planned_db",
    )

    def opened():
        raise AssertionError("bootstrap opened a database")

    monkeypatch.setattr(
        "services.leave.commands._application_session",
        opened,
    )
    user = str(uuid.uuid4())
    with pytest.raises(
        SystemExit, match="confirmation of the target database is required"
    ) as missing:
        main(["bootstrap-hr-reviewer", "--user-id", user])
    captured = capsys.readouterr()
    assert captured.out == "target database: planned_db\n"
    assert str(missing.value) == "confirmation of the target database is required"
    assert "secret-pass" not in captured.out
    assert "secret-pass" not in str(missing.value)
    assert "reviewer" not in captured.out
    assert "://" not in captured.out

    pasted = "postgresql://reviewer:secret-pass@127.0.0.1:5432/other_db"
    with pytest.raises(
        SystemExit, match="target database confirmation does not match"
    ) as mismatched:
        main(
            [
                "bootstrap-hr-reviewer",
                "--user-id",
                user,
                "--confirm-database",
                pasted,
            ]
        )
    captured = capsys.readouterr()
    assert captured.out == "target database: planned_db\n"
    assert str(mismatched.value) == "target database confirmation does not match"
    assert "secret-pass" not in captured.out
    assert "secret-pass" not in str(mismatched.value)
    assert pasted not in str(mismatched.value)

    session = _CommandSession()
    monkeypatch.setattr(
        "services.leave.commands._application_session",
        lambda: session,
    )
    monkeypatch.setattr(
        "services.leave.commands.bootstrap_hr_reviewer",
        lambda bound, requested: requested,
    )
    main(
        [
            "bootstrap-hr-reviewer",
            "--user-id",
            user,
            "--confirm-database",
            "planned_db",
        ]
    )
    captured = capsys.readouterr()
    assert captured.out == (
        f"target database: planned_db\nbootstrapped HR reviewer {user}\n"
    )
    assert session.committed is True
    assert "secret-pass" not in captured.out
    assert "://" not in captured.out


def test_command_commits_on_success_and_rolls_back_on_failure(monkeypatch, caplog, capsys):
    _confirm(monkeypatch)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://reviewer:secret-pass@127.0.0.1:5432/planned_db",
    )
    user_id = uuid.uuid4()
    session = _CommandSession()

    def succeed(bound, requested):
        assert bound is session
        assert requested == user_id
        return requested

    monkeypatch.setattr("services.leave.commands.bootstrap_hr_reviewer", succeed)
    with caplog.at_level(logging.INFO, logger="nucleus.leave.bootstrap"):
        message = run_bootstrap_command(
            user_id,
            session_factory=lambda: session,
            confirm_database="planned_db",
        )

    assert message == f"bootstrapped HR reviewer {user_id}"
    assert session.committed is True
    assert session.rolled_back is False
    assert session.closed is True
    assert len(caplog.records) == 1
    logged = caplog.records[0].getMessage()
    assert str(user_id) in logged
    assert getpass.getuser() in logged
    assert "LEAVE_HR_BOOTSTRAP_CONFIRM" not in logged
    assert "://" not in logged
    announced = capsys.readouterr().out
    assert announced == "target database: planned_db\n"
    assert "secret-pass" not in announced

    caplog.clear()
    failed = _CommandSession()

    def refuse(bound, requested):
        raise BootstrapError("user does not exist")

    monkeypatch.setattr("services.leave.commands.bootstrap_hr_reviewer", refuse)
    with caplog.at_level(logging.INFO, logger="nucleus.leave.bootstrap"):
        with pytest.raises(BootstrapError, match="user does not exist"):
            run_bootstrap_command(
                user_id,
                session_factory=lambda: failed,
                confirm_database="planned_db",
            )

    assert failed.committed is False
    assert failed.rolled_back is True
    assert failed.closed is True
    assert caplog.records == []


def test_existing_reviewer_management_still_protects_the_last_reviewer(db, monkeypatch):
    _confirm(monkeypatch)
    user = _user(db, access_level=3)
    bootstrap_hr_reviewer(db, user.user_id)

    with pytest.raises(PolicyConflict, match="last active reviewer"):
        deactivate_hr_reviewer(db, actor_user_id=user.user_id, user_id=user.user_id)

    second = _user(db)
    added = add_hr_reviewer(db, actor_user_id=user.user_id, user_id=second.user_id)
    assert added.created_by == user.user_id
    assert added.is_active is True
    removed = deactivate_hr_reviewer(
        db, actor_user_id=user.user_id, user_id=second.user_id
    )
    assert removed.is_active is False
    with pytest.raises(PolicyConflict, match="last active reviewer"):
        deactivate_hr_reviewer(db, actor_user_id=user.user_id, user_id=user.user_id)

    assert db.get(nc_leave_hr_reviewer, user.user_id).is_active is True


def test_concurrent_bootstrap_allows_one_reviewer(postgres_engine, monkeypatch):
    _confirm(monkeypatch)
    _prepare_bootstrap_table(postgres_engine)
    first_id, second_id = _seed_bootstrap_users(postgres_engine)
    holder_ready = threading.Event()
    waiter_starting = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            results["winner"] = bootstrap_hr_reviewer(session, first_id)
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding bootstrap was not released")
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
            errors.append(TimeoutError("the holding bootstrap did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        waiter_starting.set()
        try:
            bootstrap_hr_reviewer(session, second_id)
            session.commit()
            errors.append(AssertionError("the second bootstrap committed a reviewer"))
        except BootstrapError as exc:
            results["refused"] = exc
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
        lock_row = _await_bootstrap_lock(postgres_engine)
        assert lock_row.wait_event_type == "Lock"
        assert lock_row.wait_event == "relation"
        assert lock_row.locktype == "relation"
        assert lock_row.mode == "ExclusiveLock"
        assert lock_row.relname == "nc_leave_hr_reviewer"
        release_holder.set()
        holder.join(20)
        waiter.join(20)
        assert not holder.is_alive()
        assert not waiter.is_alive()
        assert errors == []
        assert results["winner"] == first_id
        assert "already completed" in str(results["refused"])
        _assert_one_reviewer(postgres_engine, first_id, second_id)
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_bootstrap_users(postgres_engine, first_id, second_id)


def _prepare_bootstrap_table(engine) -> None:
    with engine.begin() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(
                "PostgreSQL connection is not nucleus_alembic_scratch. "
                f"Refusing database {current!r}.",
                pytrace=False,
            )
        nc_leave_hr_reviewer.__table__.create(connection, checkfirst=True)
        count = connection.execute(
            text("SELECT count(*) FROM leave_ledger_it.nc_leave_hr_reviewer")
        ).scalar_one()
        if count != 0:
            pytest.fail(
                "The scratch reviewer table already contains "
                f"{count} committed rows.",
                pytrace=False,
            )


def _connected(engine) -> tuple[Session, object]:
    connection = engine.connect()
    session = Session(bind=connection)
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        session.close()
        connection.close()
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)
    return session, connection


def _seed_bootstrap_users(engine) -> tuple[uuid.UUID, uuid.UUID]:
    session, connection = _connected(engine)
    try:
        first = _user(session, access_level=1)
        second = _user(session, access_level=3)
        identity = (first.user_id, second.user_id)
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _await_bootstrap_lock(engine):
    """Poll until the second bootstrap waits on the reviewer table lock."""

    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(
                "Lock observer is not connected to nucleus_alembic_scratch. "
                f"Refusing database {current!r}.",
                pytrace=False,
            )
        deadline = time.monotonic() + 5
        statement = text(
            """
            SELECT blocked.wait_event_type,
                   blocked.wait_event,
                   waiting.locktype,
                   waiting.mode,
                   relation.relname
            FROM pg_stat_activity AS blocked
            JOIN pg_locks AS waiting
              ON waiting.pid = blocked.pid
             AND NOT waiting.granted
             AND waiting.locktype = 'relation'
             AND waiting.mode = 'ExclusiveLock'
            JOIN pg_class AS relation ON relation.oid = waiting.relation
            JOIN pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            JOIN pg_locks AS held
              ON held.relation = waiting.relation
             AND held.granted
             AND held.locktype = 'relation'
             AND held.mode = 'ExclusiveLock'
             AND held.pid <> blocked.pid
            WHERE blocked.datname = current_database()
              AND blocked.wait_event_type = 'Lock'
              AND namespace.nspname = 'leave_ledger_it'
              AND relation.relname = 'nc_leave_hr_reviewer'
            """
        )
        while time.monotonic() < deadline:
            row = connection.execute(statement).first()
            if row is not None:
                return row
            time.sleep(0.02)
        pytest.fail(
            "second bootstrap did not wait on the nc_leave_hr_reviewer table lock",
            pytrace=False,
        )
    finally:
        connection.close()


def _assert_one_reviewer(engine, winner: uuid.UUID, loser: uuid.UUID) -> None:
    session, connection = _connected(engine)
    try:
        rows = list(session.scalars(select(nc_leave_hr_reviewer)).all())
        assert [row.user_id for row in rows] == [winner]
        assert rows[0].is_active is True
        assert rows[0].created_by is None
        assert loser not in {row.user_id for row in rows}
    finally:
        session.close()
        connection.close()


def _delete_bootstrap_users(engine, first_id: uuid.UUID, second_id: uuid.UUID) -> None:
    session, connection = _connected(engine)
    try:
        ids = (first_id, second_id)
        session.execute(
            delete(nc_leave_hr_reviewer).where(nc_leave_hr_reviewer.user_id.in_(ids))
        )
        session.execute(delete(nc_user).where(nc_user.user_id.in_(ids)))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()
