"""Confirmed payroll publication.

The handler runs only after a confirmation row has been claimed. It uses the
authenticated member and the stored payroll run, then applies the existing
publication rules without committing that work.
"""

import uuid

from fastapi import HTTPException

from models.payroll.runs import nc_payroll_run
from services.payroll.access import require_payslip_workflow_operator
from services.payroll.workflow import apply_payroll_run_publication


PUBLISH_PAYROLL_RUN = "publish_payroll_run"


def publish_confirmed_payroll_run(session, member_id, arguments: dict) -> dict:
    """Recheck Payroll Admin or Super Admin authority and publish the stored run."""
    payroll_admin = require_payslip_workflow_operator({"member_id": str(member_id)}, session)
    try:
        payroll_run_code = uuid.UUID(str(arguments["payroll_run_code"]))
    except (KeyError, TypeError, ValueError) as exc:
        from services.ai.confirmation import ConfirmationInvalid

        raise ConfirmationInvalid() from exc
    payroll_run = (
        session.query(nc_payroll_run)
        .filter(nc_payroll_run.payroll_run_code == payroll_run_code)
        .with_for_update()
        .first()
    )
    if payroll_run is None:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    if payroll_run.lifecycle_status not in ("preparing", "partially_published", "published"):
        raise HTTPException(status_code=409, detail="This payroll run cannot publish reviewed payslips")
    payslips, notification_codes, published_at = apply_payroll_run_publication(
        session,
        payroll_run=payroll_run,
        payroll_admin=payroll_admin,
    )
    if notification_codes:
        from services.ai.confirmation import schedule_after_commit

        scheduled = list(notification_codes)

        def _deliver_after_commit() -> None:
            from services.payroll.notifications import deliver_notification_emails

            deliver_notification_emails(scheduled)

        schedule_after_commit(_deliver_after_commit)
    return {
        "payroll_run_code": payroll_run.payroll_run_code,
        "pay_period": payroll_run.pay_period,
        "lifecycle_status": payroll_run.lifecycle_status,
        "published_payslip_count": len(payslips),
        "published_at": published_at,
    }


PAYROLL_HANDLERS = {
    PUBLISH_PAYROLL_RUN: publish_confirmed_payroll_run,
}
