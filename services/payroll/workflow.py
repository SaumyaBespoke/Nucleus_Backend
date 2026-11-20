"""Payroll run completeness, review, and publication workflow."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import exists
from sqlalchemy.exc import SQLAlchemyError

from models.payroll.payslips import nc_payslip
from models.user import nc_user
from services.payroll.notifications import queue_payslip_published_notifications
from services.payroll.audit import record_payroll_event
from services.payroll.calculation import eligible_payroll_employee_query
from services.payroll.payslip_documents import verify_payslip_document_available
from services.payroll.payslip_versions import current_run_payslips_query


def _eligible_employee_users(db):
    return eligible_payroll_employee_query(db).with_entities(nc_user).distinct()


def _linked_payslip_exists(payroll_run_code):
    return exists().where(
        nc_payslip.payroll_run_code == payroll_run_code,
        nc_payslip.job_code == nc_user.user_id,
    )


def payroll_run_completeness(db, *, payroll_run, missing_basis: str, offset: int, limit: int) -> dict:
    """Return counts and page of eligible employees missing a payslip."""
    eligible_employees = _eligible_employee_users(db)
    expected_employee_count = eligible_employees.count()
    linked_payslip_exists = _linked_payslip_exists(payroll_run.payroll_run_code)
    published_payslip_exists = exists().where(
        nc_payslip.payroll_run_code == payroll_run.payroll_run_code,
        nc_payslip.job_code == nc_user.user_id,
        nc_payslip.lifecycle_status == "published",
    )
    linked_payslip_count = expected_employee_count - eligible_employees.filter(~linked_payslip_exists).count()
    published_payslip_count = expected_employee_count - eligible_employees.filter(~published_payslip_exists).count()
    matching_payslip_exists = linked_payslip_exists if missing_basis == "linked" else published_payslip_exists
    missing_query = eligible_employees.filter(~matching_payslip_exists)
    missing_employees = (
        missing_query.order_by(nc_user.firstName.asc(), nc_user.lastName.asc(), nc_user.user_id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "expected_employee_count": expected_employee_count,
        "linked_payslip_count": linked_payslip_count,
        "published_payslip_count": published_payslip_count,
        "missing_employee_count": missing_query.count(),
        "missing_employees": missing_employees,
    }


def apply_payroll_run_publication(db, *, payroll_run, payroll_admin) -> tuple[list, list[str], datetime]:
    """Publish reviewed payslips inside the caller's transaction.

    This reads each stored PDF to keep the existing availability rule. It does
    not create, replace, or delete a file, and it does not commit.
    """
    was_published = payroll_run.lifecycle_status == "published"
    payslips = current_run_payslips_query(db, payroll_run.payroll_run_code, lock=True).all()
    if not payslips:
        raise HTTPException(status_code=409, detail="No payslips are available for publication")
    payslips_to_publish = [payslip for payslip in payslips if payslip.lifecycle_status == "reviewed"]
    if not payslips_to_publish:
        raise HTTPException(status_code=409, detail="No reviewed payslips are available for publication")
    for payslip in payslips_to_publish:
        verify_payslip_document_available(
            payslip,
            unavailable_detail="A payslip PDF is unavailable for batch publication",
        )
    published_at = datetime.now(timezone.utc)
    for payslip in payslips_to_publish:
        payslip.lifecycle_status = "published"
        payslip.published_by = payroll_admin.user_id
        payslip.published_at = published_at
        payslip.updated_by = payroll_admin.user_id
        payslip.updated_at = published_at
    if not was_published:
        has_unresolved_payslip = any(payslip.lifecycle_status != "published" for payslip in payslips)
        payroll_run.lifecycle_status = "partially_published" if has_unresolved_payslip else "published"
    if payroll_run.lifecycle_status == "published" and not payroll_run.published_at:
        payroll_run.published_by = payroll_admin.user_id
        payroll_run.published_at = published_at
    payroll_run.updated_by = payroll_admin.user_id
    payroll_run.updated_at = published_at
    notifications = queue_payslip_published_notifications(db, payslips_to_publish, payroll_admin.user_id)
    db.flush()
    notification_codes = [str(notification.notification_code) for notification in notifications]
    record_payroll_event(
        db,
        actor_user_id=payroll_admin.user_id,
        action=(
            "published_payslips_added_to_closed_payroll"
            if was_published
            else ("payroll_run_published" if payroll_run.lifecycle_status == "published" else "payroll_run_partially_published")
        ),
        payroll_run_code=payroll_run.payroll_run_code,
        details={
            "published_payslip_count": len(payslips_to_publish),
            "lifecycle_status": payroll_run.lifecycle_status,
        },
    )
    return payslips_to_publish, notification_codes, published_at


def publish_payroll_run(db, *, payroll_run, payroll_admin) -> tuple[list, list[str], datetime]:
    """Publish reviewed payslips and commit for the existing payroll route."""
    try:
        published = apply_payroll_run_publication(db, payroll_run=payroll_run, payroll_admin=payroll_admin)
        db.commit()
        db.refresh(payroll_run)
    except SQLAlchemyError:
        db.rollback()
        raise
    return published
