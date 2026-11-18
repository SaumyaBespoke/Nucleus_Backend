"""Notification mark-read on nucleus_alembic_scratch.

Committed cases use ``postgres_engine`` and delete only the rows they
inserted. The concurrent case holds the first update until the second
session is waiting, then checks that the first committed timestamp remains.
"""

import itertools
import threading
import time
import uuid

import pytest
from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from models.leave_notification import nc_leave_outbox, nc_notification
from models.user import nc_user
from services.leave.notification_service import (
    NotificationError,
    NotificationNotFound,
    mark_notification_read,
)

_CODES = itertools.count(470000)


def _connected(engine) -> tuple[Session, object]:
    connection = engine.connect()
    session = Session(bind=connection)
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        session.close()
        connection.close()
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)
    return session, connection


def _prepare(engine) -> None:
    with engine.begin() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(f"Refusing database {current!r}.", pytrace=False)
        nc_leave_outbox.__table__.create(connection, checkfirst=True)
        nc_notification.__table__.create(connection, checkfirst=True)


def _user(session) -> nc_user:
    user = nc_user(user_code=next(_CODES), accessLevel=1, status=1, deleted=False)
    session.add(user)
    session.flush()
    return user


def _seed(engine) -> dict:
    session, connection = _connected(engine)
    try:
        owner = _user(session)
        other = _user(session)
        outbox = nc_leave_outbox(
            event_type="leave_approved",
            idempotency_key=f"read-{uuid.uuid4()}",
            payload={"source": "read"},
            status="processed",
        )
        session.add(outbox)
        session.flush()
        notice = nc_notification(
            outbox_id=outbox.outbox_id,
            recipient_user_id=owner.user_id,
            notification_type="leave_approved",
            title="Approved",
            body="Your leave was approved",
        )
        session.add(notice)
        session.flush()
        identity = {
            "notification_id": notice.notification_id,
            "outbox_id": outbox.outbox_id,
            "owner_id": owner.user_id,
            "other_id": other.user_id,
        }
        session.commit()
        return identity
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete(engine, identity: dict) -> None:
    session, connection = _connected(engine)
    try:
        session.execute(
            delete(nc_notification).where(
                nc_notification.notification_id == identity["notification_id"]
            )
        )
        session.execute(
            delete(nc_leave_outbox).where(nc_leave_outbox.outbox_id == identity["outbox_id"])
        )
        session.execute(
            delete(nc_user).where(
                nc_user.user_id.in_((identity["owner_id"], identity["other_id"]))
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _stored_read_at(engine, notification_id):
    session, connection = _connected(engine)
    try:
        row = session.get(nc_notification, notification_id)
        return None if row is None else row.read_at
    finally:
        session.close()
        connection.close()


def _await_mark_lock(engine) -> None:
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            pytest.fail(f"Lock observer is not connected to nucleus_alembic_scratch. Refusing database {current!r}.", pytrace=False)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            waiting = connection.execute(
                text(
                    """
                    SELECT blocked.pid
                    FROM pg_stat_activity AS blocked
                    WHERE blocked.datname = current_database()
                      AND blocked.wait_event_type = 'Lock'
                      AND blocked.query ILIKE '%nc_notification%'
                    """
                )
            ).first()
            if waiting is not None:
                return
            time.sleep(0.02)
        pytest.fail("second mark-read did not wait on the notification row", pytrace=False)
    finally:
        connection.close()


def test_mark_read_sets_once_and_rolls_back(postgres_engine):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine)
    try:
        session, connection = _connected(postgres_engine)
        try:
            with pytest.raises(NotificationError, match="notification_id must be a UUID"):
                mark_notification_read(
                    session,
                    user_id=identity["owner_id"],
                    notification_id="not-a-uuid",  # type: ignore[arg-type]
                )
            with pytest.raises(NotificationNotFound, match="notification does not exist"):
                mark_notification_read(
                    session,
                    user_id=identity["owner_id"],
                    notification_id=uuid.uuid4(),
                )
            with pytest.raises(NotificationNotFound, match="notification does not exist"):
                mark_notification_read(
                    session,
                    user_id=identity["other_id"],
                    notification_id=identity["notification_id"],
                )
            assert _stored_read_at(postgres_engine, identity["notification_id"]) is None

            marked = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            assert marked.read_at is not None
            session.rollback()
        finally:
            session.close()
            connection.close()

        assert _stored_read_at(postgres_engine, identity["notification_id"]) is None
        session, connection = _connected(postgres_engine)
        try:
            first = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            second = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            session.commit()
        finally:
            session.close()
            connection.close()

        assert first.read_at is not None
        assert second.read_at == first.read_at
        assert _stored_read_at(postgres_engine, identity["notification_id"]) == first.read_at
    finally:
        _delete(postgres_engine, identity)


def test_concurrent_mark_read_keeps_the_first_committed_timestamp(postgres_engine):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine)
    holder_ready = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            marked = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            results["holder"] = marked.read_at
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding mark-read was not released")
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
            errors.append(TimeoutError("the holding mark-read did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        try:
            marked = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            results["waiter"] = marked.read_at
            session.commit()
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
        _await_mark_lock(postgres_engine)
        release_holder.set()
        holder.join(15)
        waiter.join(15)
        assert errors == []
        first = results["holder"]
        assert first is not None
        assert results["waiter"] == first
        assert _stored_read_at(postgres_engine, identity["notification_id"]) == first

        session, connection = _connected(postgres_engine)
        try:
            with pytest.raises(NotificationNotFound, match="notification does not exist"):
                mark_notification_read(
                    session,
                    user_id=identity["other_id"],
                    notification_id=identity["notification_id"],
                )
            repeated = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            session.commit()
        finally:
            session.close()
            connection.close()
        assert repeated.read_at == first
        assert _stored_read_at(postgres_engine, identity["notification_id"]) == first
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete(postgres_engine, identity)


def test_rolled_back_mark_read_lets_the_waiting_session_commit(postgres_engine):
    _prepare(postgres_engine)
    identity = _seed(postgres_engine)
    holder_ready = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    results: dict[str, object] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            marked = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            results["holder"] = marked.read_at
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding mark-read was not released")
            session.rollback()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
            holder_ready.set()
        finally:
            session.close()
            connection.close()

    def _wait() -> None:
        if not holder_ready.wait(15):
            errors.append(TimeoutError("the holding mark-read did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        try:
            marked = mark_notification_read(
                session,
                user_id=identity["owner_id"],
                notification_id=identity["notification_id"],
            )
            results["waiter"] = marked.read_at
            session.commit()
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
        _await_mark_lock(postgres_engine)
        release_holder.set()
        holder.join(15)
        waiter.join(15)
        assert errors == []
        assert results["holder"] is not None
        assert results["waiter"] is not None
        stored = _stored_read_at(postgres_engine, identity["notification_id"])
        assert stored == results["waiter"]
        assert stored is not None
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete(postgres_engine, identity)
