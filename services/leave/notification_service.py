"""In-app notification reads for one login.

Listing and mark-read use ``recipient_user_id`` only. ``read_at`` is the
read marker. These operations do not send email and do not change leave
requests, balances, or ledger rows.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.leave_notification import nc_notification


class NotificationError(ValueError):
    """The notification operation was refused."""

    status_code = 422


class NotificationNotFound(NotificationError):
    """The notification does not exist for this login."""

    status_code = 404


@dataclass(frozen=True, slots=True)
class NotificationRecord:
    """One in-app event visible to its recipient."""

    notification_id: uuid.UUID
    outbox_id: uuid.UUID
    recipient_user_id: uuid.UUID
    notification_type: str
    title: str
    body: str
    leave_request_code: uuid.UUID | None
    leave_cancellation_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime


def list_notifications(
    session: Session, *, user_id: uuid.UUID
) -> tuple[NotificationRecord, ...]:
    """Return notifications stored for ``user_id``, newest first."""

    user_id = _uuid(user_id, "user_id")
    rows = session.scalars(
        select(nc_notification)
        .where(nc_notification.recipient_user_id == user_id)
        .order_by(
            nc_notification.created_at.desc(),
            nc_notification.notification_id.desc(),
        )
    ).all()
    return tuple(_record(row) for row in rows)


def mark_notification_read(
    session: Session, *, user_id: uuid.UUID, notification_id: uuid.UUID
) -> NotificationRecord:
    """Set ``read_at`` when this login owns the notification.

    A missing row and another recipient's row are both not found. The first
    read time is kept. No leave status changes.
    """

    user_id = _uuid(user_id, "user_id")
    notification_id = _uuid(notification_id, "notification_id")
    with session.begin_nested():
        row = session.get(nc_notification, notification_id)
        if row is None or row.recipient_user_id != user_id:
            raise NotificationNotFound("notification does not exist")
        if row.read_at is None:
            row.read_at = datetime.now(timezone.utc)
            session.flush()
        return _record(row)


def _record(row: nc_notification) -> NotificationRecord:
    return NotificationRecord(
        notification_id=row.notification_id,
        outbox_id=row.outbox_id,
        recipient_user_id=row.recipient_user_id,
        notification_type=row.notification_type,
        title=row.title,
        body=row.body,
        leave_request_code=row.leave_request_code,
        leave_cancellation_id=row.leave_cancellation_id,
        read_at=row.read_at,
        created_at=row.created_at,
    )


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise NotificationError(f"{name} must be a UUID")
    return value
