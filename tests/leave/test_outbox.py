"""Outbox delivery and notification reads on nucleus_alembic_scratch.

Committed cases use ``postgres_engine`` and delete only the rows they
inserted. Rolled-back cases use ``postgres_db``. Both check
``current_database()`` before writing.
"""

import itertools
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import delete, or_, select, text
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_cancellation, nc_leave_request
from models.user import nc_user
from services.leave.commands import execute_command, main, requeue_outbox, run_outbox_worker
from services.notifications import (
    NotificationNotFound,
    list_notifications,
    mark_notification_read,
)
from services.leave.outbox_service import (
    OutboxConflict,
    OutboxError,
    OutboxNotFound,
    claim_next,
    deliver_claimed,
)
from workers.leave_outbox_worker import run as run_worker

_CODES = itertools.count(310000)
YEAR = 2026
NOW = datetime(2026, 11, 18, 6, 0, tzinfo=timezone.utc)
EARLY = datetime(2000, 1, 2, tzinfo=timezone.utc)
EARLIER = datetime(2000, 1, 1, tzinfo=timezone.utc)
HALF = Decimal("0.5000")
MONDAY = date(2026, 3, 2)


@pytest.fixture(autouse=True)
def outbox_tables(postgres_engine):
    with postgres_engine.begin() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
        assert current == "nucleus_alembic_scratch"
        for model in (nc_leave_outbox, nc_notification):
            model.__table__.create(connection, checkfirst=True)


def test_delivery_error_leaves_the_committed_request(postgres_engine):
    with _retry_limits(postgres_engine, maximum=None, backoff=None):
        graph = _commit_request(postgres_engine, email="person@example.com")
        try:
            _refuse_older_due(postgres_engine, EARLY)
            outcomes = run_worker(
                _factory(postgres_engine),
                now=NOW,
                limit=1,
                email_sender=_forced_error,
            )
            session, connection = _connected(postgres_engine)
            try:
                request = session.get(nc_leave_request, graph["request_id"])
                outbox = session.get(nc_leave_outbox, graph["outbox_id"])
                notifications = _notifications(session, graph["outbox_id"])
                assert request.status == "pending"
                assert request.total_quantity == HALF
                assert request.routed_to == "manager"
                assert outcomes[0].outbox_id == graph["outbox_id"]
                assert outbox.status == "pending"
                assert outbox.attempt_count == 1
                assert outbox.email_status == "failed"
                assert outbox.email_attempt_count == 1
                assert "forced delivery error" in outbox.last_error
                assert {item.recipient_user_id for item in notifications} == {
                    graph["employee_user_id"],
                    graph["manager_id"],
                }
                assert {item.leave_request_code for item in notifications} == {graph["request_id"]}
                assert {item.notification_type for item in notifications} == {"leave_submitted"}
            finally:
                session.close()
                connection.close()
        finally:
            _delete_graph(postgres_engine, graph)


def test_second_pass_does_not_duplicate_the_notification(postgres_engine):
    graph = _commit_request(postgres_engine, email=None)
    try:
        _refuse_older_due(postgres_engine, EARLY)
        first = run_worker(_factory(postgres_engine), now=NOW, limit=1)
        original_ids = _notification_ids(postgres_engine, graph["outbox_id"])
        _reopen(postgres_engine, graph["outbox_id"])
        _refuse_older_due(postgres_engine, EARLY)
        second = run_worker(_factory(postgres_engine), now=NOW, limit=1)
        session, connection = _connected(postgres_engine)
        try:
            notifications = _notifications(session, graph["outbox_id"])
            outbox = session.get(nc_leave_outbox, graph["outbox_id"])
            assert first[0].outbox_id == graph["outbox_id"]
            assert first[0].notification_count == 2
            assert second[0].notification_count == 2
            assert second[0].status == "processed"
            assert outbox.status == "processed"
            assert {item.notification_id for item in notifications} == original_ids
        finally:
            session.close()
            connection.close()
    finally:
        _delete_graph(postgres_engine, graph)


def test_null_retry_settings_use_safe_defaults(postgres_engine):
    with _retry_limits(postgres_engine, maximum=None, backoff=None):
        graph = _commit_request(postgres_engine, email="person@example.com")
        future = _commit_future(postgres_engine, graph)
        try:
            _refuse_older_due(postgres_engine, EARLY)
            outcomes = run_worker(
                _factory(postgres_engine),
                now=NOW,
                limit=1,
                email_sender=_forced_error,
            )
            session, connection = _connected(postgres_engine)
            try:
                outbox = session.get(nc_leave_outbox, graph["outbox_id"])
                waiting = session.get(nc_leave_outbox, future)
                assert outcomes[0].status == "pending"
                assert outbox.status == "pending"
                assert outbox.attempt_count == 1
                assert outbox.next_retry_at == NOW + timedelta(seconds=60)
                assert waiting.status == "pending"
                assert waiting.attempt_count == 0
            finally:
                session.close()
                connection.close()
        finally:
            _delete_graph(postgres_engine, graph)


def test_configured_max_attempts_marks_the_event_failed(postgres_engine):
    with _retry_limits(postgres_engine, maximum=2, backoff=1):
        graph = _commit_request(postgres_engine, email="person@example.com")
        try:
            _refuse_older_due(postgres_engine, EARLY)
            first = run_worker(
                _factory(postgres_engine),
                now=NOW + timedelta(seconds=1),
                limit=1,
                email_sender=_forced_error,
            )
            _refuse_older_due(postgres_engine, EARLY)
            second = run_worker(
                _factory(postgres_engine),
                now=NOW + timedelta(seconds=2),
                limit=1,
                email_sender=_forced_error,
            )
            session, connection = _connected(postgres_engine)
            try:
                outbox = session.get(nc_leave_outbox, graph["outbox_id"])
                request = session.get(nc_leave_request, graph["request_id"])
                assert first[0].status == "pending"
                assert first[0].attempt_count == 1
                assert second[0].status == "failed"
                assert second[0].attempt_count == 2
                assert outbox.status == "failed"
                assert outbox.next_retry_at is None
                assert len(_notifications(session, graph["outbox_id"])) == 2
                assert request.status == "pending"
            finally:
                session.close()
                connection.close()
        finally:
            _delete_graph(postgres_engine, graph)


def test_two_workers_claim_different_events(postgres_engine):
    older = _commit_bare_outbox(postgres_engine, created_at=EARLIER)
    newer = _commit_bare_outbox(postgres_engine, created_at=EARLY)
    _refuse_older_due(postgres_engine, EARLIER)
    holder_ready = threading.Event()
    release_holder = threading.Event()
    errors: list[BaseException] = []
    claimed: dict[str, uuid.UUID | None] = {}

    def _hold() -> None:
        session, connection = _connected(postgres_engine)
        try:
            claimed["holder"] = claim_next(session, now=NOW)
            holder_ready.set()
            if not release_holder.wait(15):
                raise TimeoutError("the holding claim was not released")
            session.commit()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
            holder_ready.set()
        finally:
            session.close()
            connection.close()

    def _other() -> None:
        if not holder_ready.wait(15):
            errors.append(TimeoutError("the holding claim did not become ready"))
            return
        session, connection = _connected(postgres_engine)
        started = time.monotonic()
        try:
            claimed["other"] = claim_next(session, now=NOW)
            claimed["elapsed"] = time.monotonic() - started
            session.commit()
        except Exception as exc:
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            connection.close()

    holder = threading.Thread(target=_hold)
    waiter = threading.Thread(target=_other)
    try:
        holder.start()
        assert holder_ready.wait(15)
        waiter.start()
        waiter.join(5)
        assert not waiter.is_alive()
        release_holder.set()
        holder.join(15)
        waiter.join(5)
        assert errors == []
        assert claimed["holder"] == older
        assert claimed["other"] == newer
        assert claimed["elapsed"] < 2
        session, connection = _connected(postgres_engine)
        try:
            assert session.get(nc_leave_outbox, older).status == "processing"
            assert session.get(nc_leave_outbox, newer).status == "processing"
        finally:
            session.close()
            connection.close()
    finally:
        release_holder.set()
        holder.join(5)
        waiter.join(5)
        _delete_outbox(postgres_engine, older)
        _delete_outbox(postgres_engine, newer)


def test_uncommitted_outbox_is_not_claimed(postgres_engine):
    session, connection = _connected(postgres_engine)
    other, other_connection = _connected(postgres_engine)
    outbox_id = None
    try:
        row = _bare_outbox(session, created_at=EARLY)
        session.flush()
        outbox_id = row.outbox_id
        claimed = claim_next(other, now=NOW)
        assert claimed != outbox_id
        other.rollback()
    finally:
        session.rollback()
        session.close()
        connection.close()
        other.close()
        other_connection.close()


def test_recipient_rules_for_each_event(postgres_db):
    employee = _user(postgres_db, email="employee@example.com")
    manager = _user(postgres_db, email="manager@example.com")
    reviewer_a = _user(postgres_db)
    reviewer_b = _user(postgres_db)
    outsider = _user(postgres_db)
    outsider.accessLevel = 5
    postgres_db.flush()
    policy, _created_policy = _open_policy(postgres_db)
    leave_type, _created_type = _cl_type(postgres_db, policy)
    staff = _employee(postgres_db, employee)
    request = _request(postgres_db, staff, leave_type, manager)
    cancellation = nc_leave_cancellation(
        leave_request_code=request.leave_request_code,
        requested_by_user_id=employee.user_id,
        actor_kind="employee",
        reason="plans changed",
        is_after_start=False,
    )
    postgres_db.add(cancellation)
    postgres_db.flush()
    reviewers = [str(reviewer_a.user_id), str(reviewer_b.user_id)]

    def _deliver(event_type: str, payload: dict, **links) -> list[nc_notification]:
        row = _outbox(
            postgres_db,
            event_type=event_type,
            payload=payload,
            job_code=staff.job_code,
            **links,
        )
        row.status = "processing"
        row.attempt_count = 1
        postgres_db.flush()
        outcome = deliver_claimed(postgres_db, row.outbox_id, now=NOW)
        assert outcome.status == "processed"
        stored = _notifications(postgres_db, row.outbox_id)
        assert stored[0].title != ""
        assert stored[0].body != ""
        assert "thread" not in stored[0].body
        return stored

    def _recipients(rows: list[nc_notification]) -> set[uuid.UUID]:
        return {item.recipient_user_id for item in rows}

    submitted = _base_payload(employee, manager, request)
    submitted["routed_to"] = "manager"
    submitted_rows = _deliver(
        "leave_submitted",
        submitted,
        leave_request_code=request.leave_request_code,
    )
    assert _recipients(submitted_rows) == {employee.user_id, manager.user_id}
    assert submitted_rows[0].leave_request_code == request.leave_request_code
    submitted_by_recipient = {
        item.recipient_user_id: item for item in submitted_rows
    }

    employee_notice = submitted_by_recipient[employee.user_id]
    manager_notice = submitted_by_recipient[manager.user_id]

    assert employee_notice.title == "Your leave request was submitted"
    assert "Awaiting manager approval" in employee_notice.body
    assert "0.5 days" in employee_notice.body

    assert manager_notice.title == "New team leave request needs your approval"
    assert "Review leave request" in manager_notice.body

    to_hr = _base_payload(employee, None, request)
    to_hr["routed_to"] = "hr"
    to_hr["hr_admin_user_ids"] = reviewers
    hr_rows = _deliver("leave_submitted", to_hr)
    assert _recipients(hr_rows) == {
        employee.user_id,
        reviewer_a.user_id,
        reviewer_b.user_id,
    }

    hr_by_recipient = {item.recipient_user_id: item for item in hr_rows}

    assert hr_by_recipient[employee.user_id].title == "Your leave request was submitted"
    assert "Awaiting HR review" in hr_by_recipient[employee.user_id].body

    for reviewer in (reviewer_a, reviewer_b):
        notice = hr_by_recipient[reviewer.user_id]
        assert notice.title == "New leave request needs your approval"
        assert "Review leave request" in notice.body

    legacy = _base_payload(employee, None, request)
    legacy["routed_to"] = "hr"
    legacy["hr_reviewer_user_ids"] = reviewers
    assert _recipients(_deliver("leave_submitted", legacy)) == {
        employee.user_id,
        reviewer_a.user_id,
        reviewer_b.user_id,
    }
    both = dict(to_hr)
    both["hr_reviewer_user_ids"] = [str(outsider.user_id)]
    current_wins = _recipients(_deliver("leave_submitted", both))
    assert current_wins == {
        employee.user_id,
        reviewer_a.user_id,
        reviewer_b.user_id,
    }
    assert outsider.user_id not in current_wins

    approved = _base_payload(employee, manager, request)
    approved["actor_kind"] = "manager"
    approved["routed_to"] = "manager"
    assert _recipients(_deliver("leave_approved", approved)) == {employee.user_id}

    approved_hr = _base_payload(employee, None, request)
    approved_hr["actor_kind"] = "hr"
    approved_hr["routed_to"] = "hr"
    approved_hr["hr_admin_user_ids"] = reviewers
    assert _recipients(_deliver("leave_approved", approved_hr)) == {
        employee.user_id,
        reviewer_a.user_id,
        reviewer_b.user_id,
    }

    rejected_hr = _base_payload(employee, manager, request)
    rejected_hr["actor_kind"] = "hr"
    rejected_hr["routed_to"] = "manager"
    rejected_hr["hr_admin_user_ids"] = reviewers
    assert _recipients(_deliver("leave_rejected", rejected_hr)) == {
        employee.user_id,
        reviewer_a.user_id,
        reviewer_b.user_id,
    }

    rejected = _base_payload(employee, manager, request)
    rejected["actor_kind"] = "manager"
    assert _recipients(_deliver("leave_rejected", rejected)) == {employee.user_id}

    cancelled = _base_payload(employee, manager, request)
    cancelled["routed_to"] = "manager"
    cancelled["leave_cancellation_id"] = str(cancellation.leave_cancellation_id)
    cancelled_rows = _deliver(
        "leave_cancelled",
        cancelled,
        leave_request_code=request.leave_request_code,
        leave_cancellation_id=cancellation.leave_cancellation_id,
    )
    assert _recipients(cancelled_rows) == {employee.user_id, manager.user_id}
    assert cancelled_rows[0].leave_cancellation_id == cancellation.leave_cancellation_id
    assert "Cancellation" in cancelled_rows[0].body

    cancelled_hr = _base_payload(employee, None, request)
    cancelled_hr["routed_to"] = "hr"
    cancelled_hr["hr_admin_user_ids"] = reviewers
    assert _recipients(_deliver("leave_cancelled", cancelled_hr)) == {
        employee.user_id,
        reviewer_a.user_id,
        reviewer_b.user_id,
    }

    override = _base_payload(employee, manager, request)
    assert _recipients(_deliver("leave_hr_override", override)) == {
        employee.user_id,
        manager.user_id,
    }
    override_alone = _base_payload(employee, None, request)
    assert _recipients(_deliver("leave_hr_override", override_alone)) == {employee.user_id}

    accrued = {
        "user_id": str(employee.user_id),
        "type_code": "EL",
        "quantity": "1.3333",
    }
    assert _recipients(_deliver("leave_accrued", accrued)) == {employee.user_id}
    assert _recipients(
        _deliver(
            "leave_expiry_upcoming",
            {"user_id": str(employee.user_id), "type_code": "CL"},
        )
    ) == {employee.user_id}

    reminder = _base_payload(employee, manager, request)
    reminder["routed_to"] = "manager"
    assert _recipients(_deliver("leave_approval_reminder", reminder)) == {manager.user_id}
    reminder_hr = _base_payload(employee, None, request)
    reminder_hr["routed_to"] = "hr"
    reminder_hr["hr_admin_user_ids"] = reviewers
    assert _recipients(_deliver("leave_approval_reminder", reminder_hr)) == {
        reviewer_a.user_id,
        reviewer_b.user_id,
    }


def test_unconfigured_email_still_creates_the_notification(postgres_db):
    employee = _user(postgres_db, email="person@example.com")
    addressed = _outbox(
        postgres_db,
        event_type="leave_accrued",
        payload={"user_id": str(employee.user_id), "type_code": "CL", "quantity": "7.0000"},
    )
    addressed.status = "processing"
    addressed.attempt_count = 1
    missing_user = _user(postgres_db, email=None)
    missing = _outbox(
        postgres_db,
        event_type="leave_accrued",
        payload={"user_id": str(missing_user.user_id), "type_code": "SL", "quantity": "7.0000"},
    )
    missing.status = "processing"
    missing.attempt_count = 1
    postgres_db.flush()
    calls: list[tuple] = []

    def _sender(messages):
        calls.append(messages)

    skipped = deliver_claimed(postgres_db, addressed.outbox_id, now=NOW)
    no_address = deliver_claimed(
        postgres_db,
        missing.outbox_id,
        now=NOW,
        email_sender=_sender,
    )

    assert skipped.status == "processed"
    assert skipped.email_status == "skipped"
    assert skipped.notification_count == 1
    assert no_address.status == "processed"
    assert no_address.email_status == "skipped"
    assert no_address.notification_count == 1
    assert calls == []
    assert addressed.email_attempt_count == 0
    assert missing.email_attempt_count == 0


def test_successful_email_is_sent_once_and_the_notification_stays(postgres_engine):
    graph = _commit_request(postgres_engine, email="person@example.com")
    calls: list[tuple] = []

    def _sender(messages):
        calls.append(messages)

    try:
        _refuse_older_due(postgres_engine, EARLY)
        first = run_worker(
            _factory(postgres_engine),
            now=NOW,
            limit=1,
            email_sender=_sender,
        )
        original_ids = _notification_ids(postgres_engine, graph["outbox_id"])
        _refuse_older_due(postgres_engine, EARLY)
        second = run_worker(
            _factory(postgres_engine),
            now=NOW,
            limit=1,
            email_sender=_sender,
        )
        session, connection = _connected(postgres_engine)
        try:
            outbox = session.get(nc_leave_outbox, graph["outbox_id"])
            notifications = _notifications(session, graph["outbox_id"])
            assert first[0].status == "processed"
            assert first[0].email_status == "sent"
            assert first[0].notification_count == 2
            assert first[0].attempt_count == 1
            assert second == ()
            assert len(calls) == 1
            assert len(calls[0]) == 1
            message = calls[0][0]
            assert message.recipient_user_id == graph["employee_user_id"]
            assert message.email == "person@example.com"
            assert message.subject == "Your leave request was submitted"
            assert "CL" in message.body
            assert "0.5 days" in message.body
            assert "Awaiting manager approval" in message.body
            assert outbox.status == "processed"
            assert outbox.email_status == "sent"
            assert outbox.attempt_count == 1
            assert outbox.email_attempt_count == 1
            assert outbox.last_error is None
            assert outbox.next_retry_at is None
            assert outbox.processed_at is not None
            assert {item.notification_id for item in notifications} == original_ids
            assert {item.recipient_user_id for item in notifications} == {
                graph["employee_user_id"],
                graph["manager_id"],
            }
        finally:
            session.close()
            connection.close()
    finally:
        _delete_graph(postgres_engine, graph)


def test_recipient_reads_only_their_notification(postgres_db):
    employee = _user(postgres_db)
    other = _user(postgres_db)
    manager = _user(postgres_db)
    policy, _created_policy = _open_policy(postgres_db)
    leave_type, _created_type = _cl_type(postgres_db, policy)
    staff = _employee(postgres_db, employee)
    request = _request(postgres_db, staff, leave_type, manager)
    row = _outbox(
        postgres_db,
        event_type="leave_submitted",
        payload=_base_payload(employee, manager, request),
        job_code=staff.job_code,
        leave_request_code=request.leave_request_code,
    )
    row.status = "processing"
    row.attempt_count = 1
    postgres_db.flush()
    deliver_claimed(postgres_db, row.outbox_id, now=NOW)
    own = list_notifications(postgres_db, user_id=employee.user_id).notifications
    theirs = list_notifications(postgres_db, user_id=other.user_id).notifications
    assert [item.recipient_user_id for item in own] == [employee.user_id]
    assert theirs == ()

    with pytest.raises(NotificationNotFound, match="notification does not exist"):
        mark_notification_read(
            postgres_db,
            user_id=other.user_id,
            notification_id=own[0].notification_id,
        )
    unread = postgres_db.get(nc_notification, own[0].notification_id)
    assert unread.read_at is None

    marked = mark_notification_read(
        postgres_db,
        user_id=employee.user_id,
        notification_id=own[0].notification_id,
    )
    again = mark_notification_read(
        postgres_db,
        user_id=employee.user_id,
        notification_id=own[0].notification_id,
    )
    stored = postgres_db.get(nc_leave_request, request.leave_request_code)
    assert marked.read_at is not None
    assert again.read_at == marked.read_at
    assert stored.status == "pending"
    assert stored.assigned_approver_user_id == manager.user_id


def test_requeue_restores_failed_and_processing_events(postgres_db):
    processing = _bare_outbox(postgres_db, created_at=EARLIER)
    processing.status = "processing"
    processing.attempt_count = 4
    processing.last_error = "earlier failure"
    processing.next_retry_at = NOW + timedelta(days=1)
    failed = _bare_outbox(postgres_db, created_at=EARLY)
    failed.status = "failed"
    failed.attempt_count = 2
    failed.last_error = "reached the bound"
    pending = _bare_outbox(postgres_db, created_at=NOW)
    processed = _bare_outbox(postgres_db, created_at=NOW)
    processed.status = "processed"
    postgres_db.flush()
    calls: list[str] = []
    postgres_db.commit = _record(postgres_db.commit, calls)

    restored = requeue_outbox(postgres_db, processing.outbox_id)
    failed_restored = requeue_outbox(postgres_db, failed.outbox_id)

    assert restored.status == "pending"
    assert restored.attempt_count == 4
    assert restored.last_error == "earlier failure"
    assert restored.next_retry_at is None
    assert failed_restored.status == "pending"
    assert failed_restored.attempt_count == 2
    assert failed_restored.last_error == "reached the bound"
    assert processing.status == "pending"
    assert failed.status == "pending"
    with pytest.raises(OutboxConflict, match="outbox event is pending"):
        requeue_outbox(postgres_db, pending.outbox_id)
    with pytest.raises(OutboxConflict, match="outbox event is processed"):
        requeue_outbox(postgres_db, processed.outbox_id)
    with pytest.raises(OutboxNotFound, match="outbox event does not exist"):
        requeue_outbox(postgres_db, uuid.uuid4())
    with pytest.raises(OutboxError, match="outbox_id must be a UUID"):
        requeue_outbox(postgres_db, "not-a-uuid")  # type: ignore[arg-type]
    assert calls == []
    def _refuse_database():
        raise AssertionError("scheduled command opened a database")

    with pytest.raises(AssertionError, match="opened a database"):
        execute_command(["outbox-worker"], session_factory=_refuse_database)
    with pytest.raises(AssertionError, match="opened a database"):
        execute_command(
            ["requeue-outbox", "--outbox-id", str(uuid.uuid4())],
            session_factory=_refuse_database,
        )
    with pytest.raises(SystemExit):
        main(["requeue-outbox", "--outbox-id", "not-a-uuid"])


def _forced_error(_messages) -> None:
    raise RuntimeError("forced delivery error")


def _record(original, calls: list[str]):
    def _wrapped(*args, **kwargs):
        calls.append("commit")
        return original(*args, **kwargs)

    return _wrapped


def _factory(engine):
    def open_session() -> Session:
        connection = engine.connect()
        session = Session(bind=connection)
        current = session.execute(text("SELECT current_database()")).scalar_one()
        if current != "nucleus_alembic_scratch":
            session.close()
            connection.close()
            pytest.fail(f"Refusing database {current!r}.", pytrace=False)
        original = session.close

        def _close() -> None:
            original()
            connection.close()

        session.close = _close  # type: ignore[method-assign]
        return session

    return open_session


def _connected(engine) -> tuple[Session, object]:
    connection = engine.connect()
    session = Session(bind=connection)
    current = session.execute(text("SELECT current_database()")).scalar_one()
    if current != "nucleus_alembic_scratch":
        session.close()
        connection.close()
        pytest.fail(f"Refusing database {current!r}.", pytrace=False)
    return session, connection


def _refuse_older_due(engine, created_at: datetime) -> None:
    session, connection = _connected(engine)
    try:
        older = session.scalars(
            select(nc_leave_outbox.outbox_id).where(
                nc_leave_outbox.status == "pending",
                nc_leave_outbox.created_at < created_at,
                or_(
                    nc_leave_outbox.next_retry_at.is_(None),
                    nc_leave_outbox.next_retry_at <= NOW,
                ),
            )
        ).first()
        if older is not None:
            pytest.fail("scratch database has an older due outbox row", pytrace=False)
    finally:
        session.close()
        connection.close()


class _retry_limits:
    """Set the open policy's retry columns for one committed test."""

    def __init__(self, engine, *, maximum: int | None, backoff: int | None):
        self.engine = engine
        self.maximum = maximum
        self.backoff = backoff
        self.created = False
        self.policy_id: uuid.UUID | None = None
        self.previous: tuple[int | None, int | None] | None = None

    def __enter__(self):
        session, connection = _connected(self.engine)
        try:
            policy = session.scalars(
                select(nc_leave_policy).where(nc_leave_policy.effective_to.is_(None))
            ).one_or_none()
            if policy is None:
                policy = _policy(session)
                self.created = True
            else:
                self.previous = (
                    policy.outbox_max_attempts,
                    policy.outbox_backoff_seconds,
                )
            policy.outbox_max_attempts = self.maximum
            policy.outbox_backoff_seconds = self.backoff
            self.policy_id = policy.leave_policy_id
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
            connection.close()
        return self

    def __exit__(self, exc_type, exc, traceback):
        session, connection = _connected(self.engine)
        try:
            policy = session.get(nc_leave_policy, self.policy_id)
            if policy is None:
                return False
            if self.created:
                session.delete(policy)
            else:
                policy.outbox_max_attempts = self.previous[0]
                policy.outbox_backoff_seconds = self.previous[1]
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
            connection.close()
        return False


def _commit_request(engine, *, email: str | None) -> dict:
    session, connection = _connected(engine)
    created_policy = False
    created_type = False
    try:
        employee_user = _user(session, email=email)
        manager = _user(session)
        policy, created_policy = _open_policy(session)
        leave_type, created_type = _cl_type(session, policy)
        staff = _employee(session, employee_user)
        request = _request(session, staff, leave_type, manager)
        payload = _base_payload(employee_user, manager, request)
        row = _outbox(
            session,
            event_type="leave_submitted",
            payload=payload,
            job_code=staff.job_code,
            leave_request_code=request.leave_request_code,
            created_at=EARLY,
        )
        session.commit()
        return {
            "outbox_id": row.outbox_id,
            "request_id": request.leave_request_code,
            "job_code": staff.job_code,
            "employee_user_id": employee_user.user_id,
            "manager_id": manager.user_id,
            "policy_id": policy.leave_policy_id,
            "type_id": leave_type.leave_type_id,
            "created_policy": created_policy,
            "created_type": created_type,
        }
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _commit_future(engine, graph: dict) -> uuid.UUID:
    session, connection = _connected(engine)
    try:
        row = _outbox(
            session,
            event_type="leave_accrued",
            payload={
                "user_id": str(graph["employee_user_id"]),
                "type_code": "CL",
                "quantity": "1.0000",
            },
            job_code=graph["job_code"],
            created_at=EARLIER,
        )
        row.next_retry_at = NOW + timedelta(hours=1)
        session.commit()
        return row.outbox_id
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _commit_bare_outbox(engine, *, created_at: datetime) -> uuid.UUID:
    session, connection = _connected(engine)
    try:
        row = _bare_outbox(session, created_at=created_at)
        session.commit()
        return row.outbox_id
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _reopen(engine, outbox_id: uuid.UUID) -> None:
    session, connection = _connected(engine)
    try:
        row = session.get(nc_leave_outbox, outbox_id)
        row.status = "pending"
        row.processed_at = None
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_graph(engine, graph: dict) -> None:
    session, connection = _connected(engine)
    try:
        outbox_ids = select(nc_leave_outbox.outbox_id).where(
            nc_leave_outbox.job_code == graph["job_code"]
        )
        session.execute(delete(nc_notification).where(nc_notification.outbox_id.in_(outbox_ids)))
        session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.job_code == graph["job_code"]))
        session.execute(
            delete(nc_leave_cancellation).where(
                nc_leave_cancellation.leave_request_code == graph["request_id"]
            )
        )
        session.execute(
            delete(nc_leave_request).where(
                nc_leave_request.leave_request_code == graph["request_id"]
            )
        )
        if graph["created_type"]:
            session.execute(
                delete(nc_leave_type).where(nc_leave_type.leave_type_id == graph["type_id"])
            )
        if graph["created_policy"]:
            session.execute(
                delete(nc_leave_policy).where(
                    nc_leave_policy.leave_policy_id == graph["policy_id"]
                )
            )
        session.execute(
            delete(nc_EmployeeDetails).where(nc_EmployeeDetails.job_code == graph["job_code"])
        )
        session.execute(
            delete(nc_user).where(
                nc_user.user_id.in_((graph["employee_user_id"], graph["manager_id"]))
            )
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _delete_outbox(engine, outbox_id: uuid.UUID) -> None:
    session, connection = _connected(engine)
    try:
        row = session.get(nc_leave_outbox, outbox_id)
        payload_user = None if row is None else row.payload.get("user_id")
        session.execute(delete(nc_notification).where(nc_notification.outbox_id == outbox_id))
        session.execute(delete(nc_leave_outbox).where(nc_leave_outbox.outbox_id == outbox_id))
        if payload_user is not None:
            session.execute(delete(nc_user).where(nc_user.user_id == uuid.UUID(payload_user)))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        connection.close()


def _notification_ids(engine, outbox_id: uuid.UUID) -> set[uuid.UUID]:
    session, connection = _connected(engine)
    try:
        stored = _notifications(session, outbox_id)
        assert len(stored) == 2
        return {item.notification_id for item in stored}
    finally:
        session.close()
        connection.close()


def _notifications(session, outbox_id: uuid.UUID) -> list[nc_notification]:
    return list(
        session.scalars(
            select(nc_notification)
            .where(nc_notification.outbox_id == outbox_id)
            .order_by(nc_notification.recipient_user_id)
        ).all()
    )


def _user(session, *, email: str | None = None) -> nc_user:
    user = nc_user(
        user_code=next(_CODES),
        accessLevel=1,
        status=1,
        deleted=False,
        emailID=email,
    )
    session.add(user)
    session.flush()
    return user


def _employee(session, user: nc_user) -> nc_EmployeeDetails:
    employee = nc_EmployeeDetails(
        employee_code=next(_CODES),
        user_id=user.user_id,
        first_name="Outbox",
        deleted=False,
    )
    session.add(employee)
    session.flush()
    return employee


def _open_policy(session) -> tuple[nc_leave_policy, bool]:
    policy = session.scalars(
        select(nc_leave_policy).where(nc_leave_policy.effective_to.is_(None))
    ).one_or_none()
    if policy is not None:
        return policy, False
    return _policy(session), True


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
    return policy


def _cl_type(session, policy: nc_leave_policy) -> tuple[nc_leave_type, bool]:
    found = session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policy.leave_policy_id,
            nc_leave_type.type_code == "CL",
        )
    ).one_or_none()
    if found is not None:
        return found, False
    row = nc_leave_type(
        leave_policy_id=policy.leave_policy_id,
        type_code="CL",
        display_name="CL leave",
        annual_entitlement=Decimal("7.0000"),
        credit_method="upfront",
        prorate_for_new_joiner=True,
        credit_timing="year_start",
        allow_carry_forward=False,
        carry_forward_cap=None,
        expires_at_leave_year_end=True,
        is_paid=True,
        sort_order=1,
    )
    session.add(row)
    session.flush()
    return row, True


def _request(session, employee, leave_type, manager) -> nc_leave_request:
    request = nc_leave_request(
        job_code=employee.job_code,
        leave_policy_id=leave_type.leave_policy_id,
        leave_type_id=leave_type.leave_type_id,
        type_code="CL",
        leave_year=YEAR,
        status="pending",
        is_retroactive=False,
        retroactive_window_days=7,
        is_hr_exception=False,
        routed_to="manager",
        assigned_approver_user_id=manager.user_id,
        submitted_by_user_id=employee.user_id,
        start_date=MONDAY,
        end_date=MONDAY,
        total_quantity=HALF,
        reservation_cycle=1,
    )
    session.add(request)
    session.flush()
    return request


def _base_payload(employee, manager, request) -> dict:
    return {
        "leave_request_code": str(request.leave_request_code),
        "job_code": str(request.job_code),
        "user_id": str(employee.user_id),
        "type_code": "CL",
        "leave_year": YEAR,
        "start_date": MONDAY.isoformat(),
        "end_date": MONDAY.isoformat(),
        "total_quantity": "0.5000",
        "routed_to": "manager",
        "assigned_approver_user_id": None if manager is None else str(manager.user_id),
    }


def _outbox(session, *, event_type: str, payload: dict, created_at: datetime = EARLY, **links):
    row = nc_leave_outbox(
        event_type=event_type,
        idempotency_key=f"{event_type}:{uuid.uuid4()}",
        payload=payload,
        status="pending",
        created_at=created_at,
        **links,
    )
    session.add(row)
    session.flush()
    return row


def _bare_outbox(session, *, created_at: datetime) -> nc_leave_outbox:
    user = _user(session)
    return _outbox(
        session,
        event_type="leave_accrued",
        payload={"user_id": str(user.user_id), "type_code": "EL", "quantity": "1.3333"},
        created_at=created_at,
    )
