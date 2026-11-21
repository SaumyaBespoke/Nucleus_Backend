"""In-app and configurable email delivery for payroll notifications."""

import os
import smtplib
import ssl
import logging
from datetime import datetime, timezone
from email.message import EmailMessage
from uuid import UUID

from database import SessionLocal
from models.payroll.notifications import nc_payroll_notification
from models.user import nc_user
from services.notifications.inbox import (
    ANNUAL_TAX_DESTINATION,
    MODULE_PAYROLL,
    PAYSLIP_DESTINATION,
    create_in_app_notification,
)


logger = logging.getLogger(__name__)


def _enabled(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def email_delivery_configured() -> bool:
    """Return whether publishing can attempt SMTP delivery in this deployment."""
    return bool(
        _enabled(os.getenv("PAYROLL_EMAIL_ENABLED"))
        and os.getenv("SMTP_HOST", "").strip()
        and os.getenv("SMTP_FROM", "").strip()
    )


def queue_payslip_published_notifications(db, payslips, created_by) -> list[nc_payroll_notification]:
    """Queue payroll-table and centralized inbox rows after a payslip is published.

    Callers must only invoke this after the payslip document is verified
    available. Duplicate publishes for the same payslip_code are ignored by
    unique constraints on both stores. Amounts are never included in the body.
    """
    email_is_configured = email_delivery_configured()
    notifications = []
    for payslip in payslips:
        notification = nc_payroll_notification(
            user_id=payslip.job_code,
            notification_type="payslip_published",
            title="New payslip available",
            body=f"Your payslip for {payslip.pay_period} is now available.",
            resource_code=payslip.payslip_code,
            # The database record is the in-app notification. Email status
            # is tracked separately because email delivery can fail later.
            delivery_status="in_app",
            email_delivery_status="pending" if email_is_configured else "not_configured",
            email_last_error=None if email_is_configured else "Email delivery is not configured",
            created_by=created_by,
        )
        db.add(notification)
        notifications.append(notification)
        create_in_app_notification(
            db,
            recipient_user_id=payslip.job_code,
            module=MODULE_PAYROLL,
            notification_type="payslip_published",
            title="New payslip available",
            body=f"Your payslip for {payslip.pay_period} is now available.",
            resource_key=f"payslip_published:{payslip.payslip_code}",
            destination=PAYSLIP_DESTINATION,
        )
    return notifications


def queue_annual_tax_published_notification(db, computation, created_by) -> nc_payroll_notification:
    """Queue payroll-table and centralized inbox rows after a tax PDF is stored.

    Callers must invoke this only after ``statement_file_path`` is set from a
    successful PDF generation. It deliberately does not claim to be Form 16:
    Form 16 is a statutory year-end certificate and must be produced only by
    the approved compliance process. Duplicate publishes for the same
    tax_computation_code are ignored by unique constraints on both stores.
    """
    email_is_configured = email_delivery_configured()
    title = "Annual tax projection updated"
    body = f"Your payroll tax projection for FY {computation.tax_year} is available."
    notification = nc_payroll_notification(
        user_id=computation.employee_user_id,
        notification_type="annual_tax_computation_published",
        title=title,
        body=body,
        resource_code=computation.tax_computation_code,
        delivery_status="in_app",
        email_delivery_status="pending" if email_is_configured else "not_configured",
        email_last_error=None if email_is_configured else "Email delivery is not configured",
        created_by=created_by,
    )
    db.add(notification)
    create_in_app_notification(
        db,
        recipient_user_id=computation.employee_user_id,
        module=MODULE_PAYROLL,
        notification_type="annual_tax_computation_published",
        title=title,
        body=body,
        resource_key=f"annual_tax_computation_published:{computation.tax_computation_code}",
        destination=ANNUAL_TAX_DESTINATION,
    )
    return notification


def _notification_link(web_url: str, notification: nc_payroll_notification) -> str:
    if not web_url:
        return "the Nucleus HRMS payroll page"
    destination = (
        "payslips" if notification.notification_type == "payslip_published"
        else "annual-tax-statements"
    )
    return f"{web_url}/{destination}/{notification.resource_code}"


def deliver_notification_emails(notification_codes: list[str]) -> None:
    """Best-effort SMTP delivery after the publishing transaction has committed.

    A delivery failure never rolls back payroll publication. It is persisted on
    the notification for operational follow-up. Email includes only a portal
    link; sensitive payslip and tax PDFs are never attached to email.
    """
    db = SessionLocal()
    try:
        notification_ids = [UUID(notification_code) for notification_code in notification_codes]
        notifications = (
            db.query(nc_payroll_notification, nc_user)
            .join(nc_user, nc_user.user_id == nc_payroll_notification.user_id)
            .filter(
                nc_payroll_notification.notification_code.in_(notification_ids),
                nc_payroll_notification.notification_type.in_((
                    "payslip_published", "annual_tax_computation_published",
                )),
            )
            .all()
        )
        host = os.getenv("SMTP_HOST", "").strip()
        sender = os.getenv("SMTP_FROM", "").strip()
        if not email_delivery_configured():
            for notification, _ in notifications:
                notification.email_delivery_status = "not_configured"
                notification.email_last_error = "Email delivery is not configured"
            db.commit()
            return

        try:
            port = int(os.getenv("SMTP_PORT", "587"))
            if not 1 <= port <= 65535:
                raise ValueError("SMTP_PORT must be between 1 and 65535")
        except ValueError as exc:
            for notification, _ in notifications:
                notification.email_delivery_status = "failed"
                notification.email_last_error = str(exc)[:500]
            db.commit()
            logger.error("Payroll email delivery configuration is invalid: %s", exc)
            return
        username = os.getenv("SMTP_USERNAME", "").strip()
        password = os.getenv("SMTP_PASSWORD", "")
        use_ssl = _enabled(os.getenv("SMTP_USE_SSL"))
        use_starttls = _enabled(os.getenv("SMTP_STARTTLS", "true")) and not use_ssl
        web_url = os.getenv("HRMS_WEB_URL", "").rstrip("/")

        for notification, user in notifications:
            try:
                message = EmailMessage()
                message["Subject"] = notification.title
                message["From"] = sender
                message["To"] = user.emailID
                link = _notification_link(web_url, notification)
                message.set_content(f"{notification.body}\n\nOpen it here: {link}\n")
                smtp_client = (
                    smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20)
                    if use_ssl
                    else smtplib.SMTP(host, port, timeout=20)
                )
                with smtp_client as smtp:
                    if use_starttls:
                        smtp.starttls(context=ssl.create_default_context())
                    if username:
                        smtp.login(username, password)
                    smtp.send_message(message)
                notification.email_delivery_status = "sent"
                notification.email_sent_at = datetime.now(timezone.utc)
                notification.email_last_error = None
            except Exception as exc:
                notification.email_delivery_status = "failed"
                notification.email_last_error = str(exc)[:500]
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Unexpected failure while delivering payroll notification emails")
    finally:
        db.close()
