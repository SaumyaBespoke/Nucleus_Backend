"""Compatibility re-exports for LMS callers.

Shared inbox operations live in ``services.notifications``. This module
exists so existing leave imports keep resolving without depending on
leave-owned inbox logic.
"""

from services.notifications.service import (
    NotificationError,
    NotificationNotFound,
    NotificationPage,
    NotificationRecord,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    unread_notification_count,
)

__all__ = [
    "NotificationError",
    "NotificationNotFound",
    "NotificationPage",
    "NotificationRecord",
    "list_notifications",
    "mark_all_notifications_read",
    "mark_notification_read",
    "unread_notification_count",
]
