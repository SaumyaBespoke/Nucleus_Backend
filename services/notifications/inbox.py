"""Create centralized in-app notifications without a second store.

LMS continues to materialize rows via the leave outbox worker. Payroll and
employee_details call ``create_in_app_notification`` in the same database
transaction as the business write. Duplicate ``resource_key`` values are
ignored so retries do not create a second inbox row.
"""

from __future__ import annotations

import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.leave_notification import nc_notification

MODULE_LMS = "lms"
MODULE_PAYROLL = "payroll"
MODULE_EMPLOYEE_DETAILS = "employee_details"
SUPPORTED_MODULES = frozenset({MODULE_LMS, MODULE_PAYROLL, MODULE_EMPLOYEE_DETAILS})

LMS_DESTINATION = "/dashboard?open=time-payroll&view=leaves"
PAYSLIP_DESTINATION = "/dashboard?open=time-payroll&view=payslips"
ANNUAL_TAX_DESTINATION = "/dashboard?open=time-payroll&view=annual-tax-statements"
EMPLOYEE_PROFILE_DESTINATION = "/dashboard?open=profile"

# Partial unique index created by alembic revision 20261121_23.
DEDUPE_CONSTRAINT = "uq_nc_notification_recipient_type_resource"


def _is_dedupe_integrity_error(exc: IntegrityError) -> bool:
    """Return True only for the recipient/type/resource_key unique index."""

    origin = getattr(exc, "orig", None)
    diagnostic = getattr(origin, "diag", None)
    if getattr(diagnostic, "constraint_name", None) == DEDUPE_CONSTRAINT:
        return True
    text = str(origin if origin is not None else exc)
    return DEDUPE_CONSTRAINT in text


def create_in_app_notification(
    session: Session,
    *,
    recipient_user_id: uuid.UUID,
    module: str,
    notification_type: str,
    title: str,
    body: str,
    resource_key: str,
    destination: str | None = None,
    outbox_id: uuid.UUID | None = None,
    leave_request_code: uuid.UUID | None = None,
    leave_cancellation_id: uuid.UUID | None = None,
) -> nc_notification | None:
    """Insert one inbox row or return None when the resource key already exists.

    Never raises for a duplicate resource key. Other integrity errors
    (foreign keys, check constraints, unrelated unique indexes) propagate.
    Does not commit the session.
    """
    if module not in SUPPORTED_MODULES:
        raise ValueError(f"unsupported notification module: {module}")
    key = (resource_key or "").strip()
    if not key:
        raise ValueError("resource_key is required")
    title_text = (title or "").strip()
    body_text = (body or "").strip()
    if not title_text or not body_text:
        raise ValueError("title and body are required")

    row = nc_notification(
        outbox_id=outbox_id,
        recipient_user_id=recipient_user_id,
        module=module,
        notification_type=notification_type.strip(),
        title=title_text[:150],
        body=body_text[:1000],
        destination=(destination or None),
        resource_key=key[:150],
        leave_request_code=leave_request_code,
        leave_cancellation_id=leave_cancellation_id,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        if _is_dedupe_integrity_error(exc):
            return None
        raise
    return row
