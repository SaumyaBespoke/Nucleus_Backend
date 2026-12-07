"""Claim committed outbox events and create in-app notifications.

The leave transaction inserts ``nc_leave_outbox`` and does not insert
``nc_notification``. This module reads only rows that are already visible
in the caller session. It does not commit or roll back that session, and it
does not change balances, requests, or ledger rows.

Recipients come from the facts stored on the event: the employee, the
snapshotted approver, and the HR reviewers captured when the event was
written. A later membership change does not add or remove recipients.
A ``leave_approval_reminder`` whose request is no longer ``pending`` is
marked processed and creates no notification and no email.

Email is optional. With no sender configured, email is skipped and the
in-app rows still stand. A sender failure keeps those rows and records
retry state on the outbox.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from utils.decimal_formatting import format_quantity

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_leave_policy
from models.leave_request import nc_leave_request
from models.user import nc_user
from services.notifications.inbox import LMS_DESTINATION, MODULE_LMS

_EVENT_TYPES = frozenset(
    {
        "leave_submitted",
        "leave_approved",
        "leave_rejected",
        "leave_cancelled",
        "leave_hr_override",
        "leave_accrued",
        "leave_expiry_upcoming",
        "leave_approval_reminder",
    }
)
_TITLES = {
    "leave_submitted": "Leave submitted",
    "leave_approved": "Leave approved",
    "leave_rejected": "Leave rejected",
    "leave_cancelled": "Leave cancelled",
    "leave_hr_override": "Leave overridden",
    "leave_accrued": "Leave accrued",
    "leave_expiry_upcoming": "Leave expiry upcoming",
    "leave_approval_reminder": "Leave approval reminder",
}
_ERROR_LIMIT = 500


class OutboxError(ValueError):
    """The outbox operation was refused."""

    status_code = 422


class OutboxNotFound(OutboxError):
    """The outbox event does not exist."""

    status_code = 404


class OutboxConflict(OutboxError):
    """The outbox event is not in a state this operation accepts."""

    status_code = 409


@dataclass(frozen=True, slots=True)
class OutboundEmail:
    """One optional email built from an in-app notification.

    This is the message a confirmed transport would send. This module does
    not open a connection or import a mail library.
    """

    recipient_user_id: uuid.UUID
    email: str
    subject: str
    body: str


@dataclass(frozen=True, slots=True)
class OutboxOutcome:
    """The outbox state after one delivery attempt."""

    outbox_id: uuid.UUID
    status: str
    attempt_count: int
    notification_count: int
    email_status: str | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class OutboxRecord:
    """The outbox row after an operator requeue."""

    outbox_id: uuid.UUID
    event_type: str
    status: str
    attempt_count: int
    last_error: str | None
    next_retry_at: datetime | None


EmailSender = Callable[[tuple[OutboundEmail, ...]], None]


def claim_next(session: Session, *, now: datetime | None = None) -> uuid.UUID | None:
    """Lock one due ``pending`` row and mark it ``processing``.

    PostgreSQL uses ``FOR UPDATE SKIP LOCKED``, so a second worker takes a
    different row or nothing. Rows whose ``next_retry_at`` is still in the
    future stay pending. The caller commits this claim.
    """

    moment = _moment(now)
    statement = (
        select(nc_leave_outbox)
        .where(
            nc_leave_outbox.status == "pending",
            or_(
                nc_leave_outbox.next_retry_at.is_(None),
                nc_leave_outbox.next_retry_at <= moment,
            ),
        )
        .order_by(nc_leave_outbox.created_at, nc_leave_outbox.outbox_id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update(skip_locked=True)
    row = session.scalars(statement).first()
    if row is None:
        return None
    row.status = "processing"
    row.attempt_count = row.attempt_count + 1
    row.last_attempt_at = moment
    session.flush()
    return row.outbox_id


def deliver_claimed(
    session: Session,
    outbox_id: uuid.UUID,
    *,
    now: datetime | None = None,
    email_sender: EmailSender | None = None,
) -> OutboxOutcome:
    """Create in-app rows for one claimed event and record the attempt.

    The row must already be ``processing``. Notification inserts are kept
    when email fails. A delivery error moves the row back to ``pending``,
    or to ``failed`` when the configured maximum attempt count is reached.
    Null retry settings use safe defaults of 5 attempts and 60 seconds
    between retries. A reminder whose request is not still ``pending`` is
    processed with no notification and no email.
    """

    moment = _moment(now)
    outbox_id = _uuid(outbox_id, "outbox_id")
    if email_sender is not None and not callable(email_sender):
        raise OutboxError("email_sender must be callable")
    with session.begin_nested():
        row = _lock_outbox(session, outbox_id)
        if row is None:
            raise OutboxNotFound("outbox event does not exist")
        if row.status != "processing":
            raise OutboxConflict(f"outbox event is {row.status}")
        if _reminder_no_longer_pending(session, row):
            row.email_status = "skipped"
            row.status = "processed"
            row.processed_at = moment
            row.next_retry_at = None
            row.last_error = None
            session.flush()
            return _outcome(session, row)
        try:
            _create_notifications(session, row)
            _consider_email(session, row, email_sender)
        except Exception as exc:
            _fail_attempt(session, row, exc, moment)
            session.flush()
            return _outcome(session, row)
        row.status = "processed"
        row.processed_at = moment
        row.next_retry_at = None
        row.last_error = None
        session.flush()
        return _outcome(session, row)


def process_next(
    session: Session,
    *,
    now: datetime | None = None,
    email_sender: EmailSender | None = None,
) -> OutboxOutcome | None:
    """Claim one due event and deliver it in the caller session.

    Returns ``None`` when no due row is visible. The caller commits.
    """

    outbox_id = claim_next(session, now=now)
    if outbox_id is None:
        return None
    return deliver_claimed(
        session,
        outbox_id,
        now=now,
        email_sender=email_sender,
    )


def requeue_outbox(session: Session, outbox_id: uuid.UUID) -> OutboxRecord:
    """Return one ``processing`` or ``failed`` event to ``pending``.

    Attempt count, last error, and last attempt time stay as stored.
    ``next_retry_at`` is cleared so the event is due again. Leave rows are
    not read or written.
    """

    outbox_id = _uuid(outbox_id, "outbox_id")
    with session.begin_nested():
        row = _lock_outbox(session, outbox_id)
        if row is None:
            raise OutboxNotFound("outbox event does not exist")
        if row.status not in ("processing", "failed"):
            raise OutboxConflict(f"outbox event is {row.status}")
        row.status = "pending"
        row.next_retry_at = None
        session.flush()
        return OutboxRecord(
            outbox_id=row.outbox_id,
            event_type=row.event_type,
            status=row.status,
            attempt_count=row.attempt_count,
            last_error=row.last_error,
            next_retry_at=row.next_retry_at,
        )


def _reminder_no_longer_pending(session: Session, row: nc_leave_outbox) -> bool:
    """True when a reminder's request exists and is not ``pending``.

    A reminder with no request id keeps the payload recipients. A stored
    id that no longer matches a request is treated as obsolete.
    """

    if row.event_type != "leave_approval_reminder":
        return False
    request_id = row.leave_request_code
    if request_id is None:
        payload = row.payload if type(row.payload) is dict else {}
        raw = payload.get("leave_request_code")
        if type(raw) is not str:
            return False
        try:
            request_id = uuid.UUID(raw)
        except ValueError:
            return False
    request = session.get(nc_leave_request, request_id)
    if request is None:
        return True
    return request.status != "pending"


def _create_notifications(session: Session, row: nc_leave_outbox) -> None:
    payload = _payload(row)
    recipients = _recipients(row.event_type, payload)

    existing = set(
        session.scalars(
            select(nc_notification.recipient_user_id).where(
                nc_notification.outbox_id == row.outbox_id
            )
        ).all()
    )

    for recipient in recipients:
        if recipient in existing:
            continue

        title, body = _text(row.event_type, payload, recipient)

        try:
            with session.begin_nested():
                session.add(
                    nc_notification(
                        outbox_id=row.outbox_id,
                        recipient_user_id=recipient,
                        module=MODULE_LMS,
                        notification_type=row.event_type,
                        title=title,
                        body=body,
                        destination=LMS_DESTINATION,
                        resource_key=row.idempotency_key[:150],
                        leave_request_code=row.leave_request_code,
                        leave_cancellation_id=row.leave_cancellation_id,
                    )
                )
                session.flush()
        except IntegrityError as exc:
            if not _duplicate_recipient(exc):
                raise
        else:
            existing.add(recipient)


def _consider_email(
    session: Session,
    row: nc_leave_outbox,
    email_sender: EmailSender | None,
) -> None:
    """Skip email when no sender is configured or no recipient has an address.

    A configured sender is called only after the in-app rows exist. Its
    exception is recorded by the caller and does not remove those rows.
    """

    if email_sender is None:
        row.email_status = "skipped"
        return
    messages = _messages(session, row)
    if not messages:
        row.email_status = "skipped"
        return
    row.email_attempt_count = row.email_attempt_count + 1
    row.email_status = "pending"
    try:
        email_sender(messages)
    except Exception as exc:
        row.email_status = "failed"
        message = str(exc).strip() or "email delivery failed"
        raise OutboxError(message) from exc
    row.email_status = "sent"


def _messages(session: Session, row: nc_leave_outbox) -> tuple[OutboundEmail, ...]:
    notifications = session.scalars(
        select(nc_notification)
        .where(nc_notification.outbox_id == row.outbox_id)
        .order_by(nc_notification.recipient_user_id)
    ).all()
    messages: list[OutboundEmail] = []
    for notification in notifications:
        user = session.get(nc_user, notification.recipient_user_id)
        address = None if user is None else user.emailID
        if type(address) is not str or address.strip() == "":
            continue
        messages.append(
            OutboundEmail(
                recipient_user_id=notification.recipient_user_id,
                email=address.strip(),
                subject=notification.title,
                body=notification.body,
            )
        )
    return tuple(messages)


def _fail_attempt(
    session: Session,
    row: nc_leave_outbox,
    exc: Exception,
    moment: datetime,
) -> None:
    maximum, backoff = _retry_limits(session)
    row.last_error = _error_text(exc)
    row.last_attempt_at = moment
    if maximum is not None and row.attempt_count >= maximum:
        row.status = "failed"
        row.next_retry_at = None
        return
    row.status = "pending"
    if backoff is None:
        row.next_retry_at = None
        return
    row.next_retry_at = moment + timedelta(seconds=backoff)


def _retry_limits(session: Session) -> tuple[int, int]:
    """Read configured retry limits, using safe defaults for null values."""

    default_maximum = 5
    default_backoff = 60

    policy = session.scalars(
        select(nc_leave_policy).where(nc_leave_policy.effective_to.is_(None))
    ).one_or_none()

    if policy is None:
        return default_maximum, default_backoff

    maximum = policy.outbox_max_attempts
    backoff = policy.outbox_backoff_seconds

    if type(maximum) is not int:
        maximum = default_maximum

    if type(backoff) is not int:
        backoff = default_backoff

    return maximum, backoff


def _recipients(event_type: str, payload: dict) -> tuple[uuid.UUID, ...]:
    """Resolve the design's recipient rule from the committed payload."""

    if event_type not in _EVENT_TYPES:
        raise OutboxError("event_type is not supported")
    employee = _optional_user(payload, "user_id")
    manager = _optional_user(payload, "assigned_approver_user_id")
    reviewers = _hr_admin_ids(payload)
    routed_to = payload.get("routed_to")
    actor_kind = payload.get("actor_kind")

    if event_type in ("leave_accrued", "leave_expiry_upcoming"):
        return _require_employee(employee)
    if event_type == "leave_approval_reminder":
        return _approvers(routed_to, manager, reviewers)
    if event_type == "leave_hr_override":
        return _employee_and_manager(employee, manager)
    if event_type == "leave_approved":
        if actor_kind == "hr" and routed_to == "hr":
            return _employee_and_reviewers(employee, reviewers)
        return _require_employee(employee)
    if event_type == "leave_rejected":
        if actor_kind == "hr":
            return _employee_and_reviewers(employee, reviewers)
        return _require_employee(employee)
    if event_type in ("leave_submitted", "leave_cancelled"):
        if routed_to == "hr":
            return _employee_and_reviewers(employee, reviewers)
        return _employee_and_manager(employee, manager)
    raise OutboxError("event_type is not supported")


def _approvers(
    routed_to: object,
    manager: uuid.UUID | None,
    reviewers: tuple[uuid.UUID, ...],
) -> tuple[uuid.UUID, ...]:
    if routed_to == "hr":
        return reviewers
    if routed_to == "manager" and manager is not None:
        return (manager,)
    if routed_to == "manager":
        return ()
    raise OutboxError("routed_to is not supported")


def _employee_and_manager(
    employee: uuid.UUID | None, manager: uuid.UUID | None
) -> tuple[uuid.UUID, ...]:
    values = list(_require_employee(employee))
    if manager is not None:
        values.append(manager)
    return _unique(values)


def _employee_and_reviewers(
    employee: uuid.UUID | None, reviewers: tuple[uuid.UUID, ...]
) -> tuple[uuid.UUID, ...]:
    return _unique([*_require_employee(employee), *reviewers])


def _require_employee(employee: uuid.UUID | None) -> tuple[uuid.UUID, ...]:
    if employee is None:
        raise OutboxError("user_id is required")
    return (employee,)


def _text(
    event_type: str,
    payload: dict,
    recipient: uuid.UUID,
) -> tuple[str, str]:
    employee = _optional_user(payload, "user_id")
    manager = _optional_user(payload, "assigned_approver_user_id")
    reviewers = _hr_admin_ids(payload)

    is_employee = recipient == employee
    is_manager = recipient == manager
    is_hr = recipient in reviewers

    if is_employee:
        role = "employee"
    elif is_hr:
        role = "hr"
    elif is_manager:
        role = "manager"
    else:
        role = "other"

    type_code = payload.get("type_code")
    leave_type = (
        type_code.strip()
        if isinstance(type_code, str) and type_code.strip()
        else "Leave"
    )

    start = payload.get("start_date")
    end = payload.get("end_date")

    if isinstance(start, str) and isinstance(end, str) and start and end:
        date_range = start if start == end else f"{start}–{end}"
    else:
        date_range = None

    quantity = payload.get("total_quantity")
    if quantity is None:
        quantity = payload.get("quantity")

    duration = None
    if quantity is not None and str(quantity).strip():
        duration = f"{format_quantity(str(quantity).strip())} days"

    details = [leave_type]
    # Managers and HR see who the leave belongs to (QA: name missing in notifications).
    name = payload.get("employee_name")
    if role != "employee" and isinstance(name, str) and name.strip():
        details.insert(0, name.strip())
    if date_range:
        details.append(date_range)
    if duration:
        details.append(duration)

    status_line = None

    if event_type == "leave_submitted":
        if role == "employee":
            title = "Your leave request was submitted"
            status_line = (
                "Awaiting HR review"
                if payload.get("routed_to") == "hr"
                else "Awaiting manager approval"
            )
        elif role == "hr":
            title = "New leave request needs your approval"
            status_line = "Review leave request"
        elif role == "manager":
            title = (
                f"{name.strip()} requested leave"
                if isinstance(name, str) and name.strip()
                else "New team leave request needs your approval"
            )
            status_line = "Review leave request"
        else:
            title = "Leave request submitted"

    elif event_type == "leave_approved":
        if role == "employee":
            title = "Your leave request was approved"
        elif role == "hr":
            title = "Leave request decision recorded"
        else:
            title = "Leave approved"
        status_line = "Decision: Approved"

    elif event_type == "leave_rejected":
        if role == "employee":
            title = "Your leave request was rejected"
        elif role == "hr":
            title = "Leave request decision recorded"
        else:
            title = "Leave rejected"
        status_line = "Decision: Rejected"

    elif event_type == "leave_cancelled":
        who = name.strip() if isinstance(name, str) and name.strip() else None
        if role == "employee":
            title = "Your leave request was cancelled"
        elif who:
            title = f"{who} cancelled leave" if payload.get("actor_kind") == "employee" else f"Leave cancelled for {who}"
        else:
            title = "Leave request cancelled"
        status_line = "Cancellation recorded"

    elif event_type == "leave_hr_override":
        title = (
            "Your leave request was updated by HR"
            if role == "employee"
            else "Leave request updated by HR"
        )

    elif event_type == "leave_accrued":
        title = "Earned Leave credited"

    elif event_type == "leave_expiry_upcoming":
        title = "Your leave balance is expiring soon"

    elif event_type == "leave_approval_reminder":
        title = (
            "Leave request awaiting HR review"
            if role == "hr"
            else "Leave request awaiting your approval"
        )

    else:
        title = _TITLES[event_type]

    body_parts = [" · ".join(details)]

    if status_line:
        body_parts.append(status_line)

    return title, "\n".join(body_parts)[:1000]


def _payload(row: nc_leave_outbox) -> dict:
    if type(row.payload) is not dict:
        raise OutboxError("payload must be an object")
    return row.payload


def _optional_user(payload: dict, name: str) -> uuid.UUID | None:
    value = payload.get(name)
    if value is None:
        return None
    return _payload_uuid(value, name)


def _hr_admin_ids(payload: dict) -> tuple[uuid.UUID, ...]:
    """Read HR recipients from the current or previous payload key.

    New events store ``hr_admin_user_ids``. Events already waiting in the
    outbox may still store ``hr_reviewer_user_ids``. The current key wins
    when both are present. Idempotency keys are unchanged.
    """

    if "hr_admin_user_ids" in payload:
        return _user_list(payload, "hr_admin_user_ids")
    if "hr_reviewer_user_ids" in payload:
        return _user_list(payload, "hr_reviewer_user_ids")
    return ()


def _user_list(payload: dict, name: str) -> tuple[uuid.UUID, ...]:
    value = payload.get(name)
    if value is None:
        return ()
    if type(value) is not list:
        raise OutboxError(f"{name} must be a list")
    return _unique([_payload_uuid(item, name) for item in value])


def _unique(values: list[uuid.UUID]) -> tuple[uuid.UUID, ...]:
    seen: set[uuid.UUID] = set()
    ordered: list[uuid.UUID] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return tuple(ordered)


def _payload_uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is uuid.UUID:
        return value
    if type(value) is not str:
        raise OutboxError(f"{name} must be a UUID")
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise OutboxError(f"{name} must be a UUID") from exc


def _lock_outbox(session: Session, outbox_id: uuid.UUID) -> nc_leave_outbox | None:
    statement = (
        select(nc_leave_outbox)
        .where(nc_leave_outbox.outbox_id == outbox_id)
        .execution_options(populate_existing=True)
    )
    if _postgresql(session):
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def _outcome(session: Session, row: nc_leave_outbox) -> OutboxOutcome:
    count = session.scalar(
        select(func.count())
        .select_from(nc_notification)
        .where(nc_notification.outbox_id == row.outbox_id)
    )
    return OutboxOutcome(
        outbox_id=row.outbox_id,
        status=row.status,
        attempt_count=row.attempt_count,
        notification_count=count,
        email_status=row.email_status,
        last_error=row.last_error,
    )


def _duplicate_recipient(exc: IntegrityError) -> bool:
    origin = getattr(exc, "orig", None)
    diagnostic = getattr(origin, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == "uq_nc_notification_outbox_recipient":
        return True
    return "uq_nc_notification_outbox_recipient" in str(origin)


def _error_text(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    return text[:_ERROR_LIMIT]


def _moment(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if type(value) is not datetime or value.tzinfo is None:
        raise OutboxError("now must be a timezone-aware datetime")
    return value


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise OutboxError(f"{name} must be a UUID")
    return value


def _postgresql(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"
