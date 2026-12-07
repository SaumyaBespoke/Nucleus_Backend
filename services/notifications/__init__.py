"""Centralized in-app notifications shared across HRMS modules.

Producers:
- LMS outbox worker inserts via ``create_in_app_notification`` fields / direct rows
- Payroll publish dual-writes via ``create_in_app_notification``
- Employee Details events via ``services.notifications.employee_events``

Consumers use the inbox operations in ``services.notifications.service``.
"""

from services.notifications.inbox import (
    EMPLOYEE_PROFILE_DESTINATION,
    LMS_DESTINATION,
    MODULE_EMPLOYEE_DETAILS,
    MODULE_LMS,
    MODULE_PAYROLL,
    PAYSLIP_DESTINATION,
    SUPPORTED_MODULES,
    create_in_app_notification,
)
from services.notifications.service import (
    NotificationError,
    NotificationNotFound,
    NotificationPage,
    NotificationRecord,
    clear_all_notifications,
    clear_notification,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
    unread_notification_count,
)

__all__ = [
    "EMPLOYEE_PROFILE_DESTINATION",
    "LMS_DESTINATION",
    "MODULE_EMPLOYEE_DETAILS",
    "MODULE_LMS",
    "MODULE_PAYROLL",
    "PAYSLIP_DESTINATION",
    "SUPPORTED_MODULES",
    "NotificationError",
    "NotificationNotFound",
    "NotificationPage",
    "NotificationRecord",
    "create_in_app_notification",
    "list_notifications",
    "mark_all_notifications_read",
    "mark_notification_read",
    "unread_notification_count",
]
