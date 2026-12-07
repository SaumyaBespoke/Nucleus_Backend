"""Shared in-app notification inbox operations.

Listing and mark-read use ``recipient_user_id`` only. ``read_at`` is the
read marker. These operations do not send email and do not change leave
requests, balances, ledger rows, payroll, or employee profile data.

Module-specific producers (LMS outbox, payroll publish, employee details)
call ``create_in_app_notification``; they do not own this read path.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select, update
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
    outbox_id: uuid.UUID | None
    recipient_user_id: uuid.UUID
    module: str
    notification_type: str
    title: str
    body: str
    destination: str | None
    resource_key: str | None
    leave_request_code: uuid.UUID | None
    leave_cancellation_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NotificationPage:
    total: int
    unread_count: int
    offset: int
    limit: int
    notifications: tuple[NotificationRecord, ...]


def list_notifications(
    session: Session,
    *,
    user_id: uuid.UUID,
    module: str | None = None,
    unread_only: bool = False,
    offset: int = 0,
    limit: int = 50,
) -> NotificationPage:
    """Return notifications stored for ``user_id``, newest first."""

    user_id = _uuid(user_id, "user_id")
    offset = max(0, int(offset))
    limit = min(100, max(1, int(limit)))

    filters = [
        nc_notification.recipient_user_id == user_id,
        nc_notification.module != "payroll",
        nc_notification.cleared_at.is_(None),
    ]
    if module:
        filters.append(nc_notification.module == module.strip())
    if unread_only:
        filters.append(nc_notification.read_at.is_(None))

    total = session.scalar(
        select(func.count()).select_from(nc_notification).where(*filters)
    ) or 0
    unread_count = session.scalar(
        select(func.count())
        .select_from(nc_notification)
        .where(
            nc_notification.recipient_user_id == user_id,
            nc_notification.module != "payroll",
            nc_notification.read_at.is_(None),
            nc_notification.cleared_at.is_(None),
        )
    ) or 0
    rows = session.scalars(
        select(nc_notification)
        .where(*filters)
        .order_by(
            nc_notification.created_at.desc(),
            nc_notification.notification_id.desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()
    return NotificationPage(
        total=int(total),
        unread_count=int(unread_count),
        offset=offset,
        limit=limit,
        notifications=tuple(_record(row) for row in rows),
    )


def unread_notification_count(session: Session, *, user_id: uuid.UUID) -> int:
    user_id = _uuid(user_id, "user_id")
    count = session.scalar(
        select(func.count())
        .select_from(nc_notification)
        .where(
            nc_notification.recipient_user_id == user_id,
            nc_notification.module != "payroll",
            nc_notification.read_at.is_(None),
            nc_notification.cleared_at.is_(None),
        )
    )
    return int(count or 0)


def mark_notification_read(
    session: Session, *, user_id: uuid.UUID, notification_id: uuid.UUID
) -> NotificationRecord:
    """Set ``read_at`` when this login owns the notification."""

    user_id = _uuid(user_id, "user_id")
    notification_id = _uuid(notification_id, "notification_id")
    with session.begin_nested():
        session.connection().execute(
            update(nc_notification)
            .where(
                nc_notification.notification_id == notification_id,
                nc_notification.recipient_user_id == user_id,
                nc_notification.module != "payroll",
                nc_notification.read_at.is_(None),
            )
            .values(read_at=datetime.now(timezone.utc))
        )
        row = session.scalars(
            select(nc_notification)
            .where(
                nc_notification.notification_id == notification_id,
                nc_notification.recipient_user_id == user_id,
                nc_notification.module != "payroll",
            )
            .execution_options(populate_existing=True)
        ).one_or_none()
        if row is None:
            raise NotificationNotFound("notification does not exist")
        return _record(row)


def mark_all_notifications_read(session: Session, *, user_id: uuid.UUID) -> int:
    """Mark every unread notification for this login as read. Returns updated count."""

    user_id = _uuid(user_id, "user_id")
    result = session.connection().execute(
        update(nc_notification)
        .where(
            nc_notification.recipient_user_id == user_id,
            nc_notification.module != "payroll",
            nc_notification.read_at.is_(None),
            nc_notification.cleared_at.is_(None),
        )
        .values(read_at=datetime.now(timezone.utc))
    )
    return int(result.rowcount or 0)


def clear_notification(session: Session, *, user_id: uuid.UUID, notification_id: uuid.UUID) -> int:
    """Clear one notification from this login's inbox. Returns 1 when cleared, 0 if already cleared."""

    user_id = _uuid(user_id, "user_id")
    notification_id = _uuid(notification_id, "notification_id")
    owned = session.scalar(
        select(func.count())
        .select_from(nc_notification)
        .where(
            nc_notification.notification_id == notification_id,
            nc_notification.recipient_user_id == user_id,
            nc_notification.module != "payroll",
        )
    )
    if not owned:
        raise NotificationNotFound("notification does not exist")
    now = datetime.now(timezone.utc)
    result = session.connection().execute(
        update(nc_notification)
        .where(
            nc_notification.notification_id == notification_id,
            nc_notification.recipient_user_id == user_id,
            nc_notification.module != "payroll",
            nc_notification.cleared_at.is_(None),
        )
        .values(cleared_at=now, read_at=func.coalesce(nc_notification.read_at, now))
    )
    return int(result.rowcount or 0)


def clear_all_notifications(session: Session, *, user_id: uuid.UUID, module: str | None = None) -> int:
    """Clear every notification in this login's inbox (optionally one module). Returns the count."""

    user_id = _uuid(user_id, "user_id")
    filters = [
        nc_notification.recipient_user_id == user_id,
        nc_notification.module != "payroll",
        nc_notification.cleared_at.is_(None),
    ]
    if module:
        filters.append(nc_notification.module == module.strip())
    now = datetime.now(timezone.utc)
    result = session.connection().execute(
        update(nc_notification)
        .where(*filters)
        .values(cleared_at=now, read_at=func.coalesce(nc_notification.read_at, now))
    )
    return int(result.rowcount or 0)


def _record(row: nc_notification) -> NotificationRecord:
    return NotificationRecord(
        notification_id=row.notification_id,
        outbox_id=row.outbox_id,
        recipient_user_id=row.recipient_user_id,
        module=getattr(row, "module", None) or "lms",
        notification_type=row.notification_type,
        title=row.title,
        body=row.body,
        destination=getattr(row, "destination", None),
        resource_key=getattr(row, "resource_key", None),
        leave_request_code=row.leave_request_code,
        leave_cancellation_id=row.leave_cancellation_id,
        read_at=row.read_at,
        created_at=row.created_at,
    )


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise NotificationError(f"{name} must be a UUID")
    return value
