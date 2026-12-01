from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
import security
from database import get_db
from models.payroll.payslips import nc_payslip
from models.payroll.payslip_lines import nc_payslip_line
from models.payroll.runs import nc_payroll_run
from schemas.payroll.payslips import (
    ReviewPayslipRequest,
    ReviewPayslipResponse,
    PublishPayslipRequest,
    PublishPayslipResponse,
    CorrectPayslipRequest,
    CorrectPayslipResponse,
    RejectPayslipRequest,
    RejectPayslipResponse,
    ReplaceRejectedPayslipRequest,
    ReplaceRejectedPayslipResponse,
)
from models.employeeDetails import nc_EmployeeDetails
from services.payroll.notifications import deliver_notification_emails, queue_payslip_published_notifications
from services.payroll.payslip_documents import (
    attach_generated_payslip_pdf,
    delete_stored_payslip_document,
    verify_payslip_document_available,
)
from services.payroll.storage import PayslipDocumentStorageError
from services.payroll.audit import record_payroll_event
from services.payroll.access import require_active_payroll_admin, require_payslip_workflow_operator
from services.payroll.payslip_versions import (
    current_run_payslips_query,
    has_newer_payslip_version,
)

router = APIRouter()


def _allows_payslip_work(payroll_run: nc_payroll_run, payslip: nc_payslip) -> bool:
    """Allow work on an unpublished payslip in any supported monthly run state.

    A published run can receive a first payslip for a missed employee or a
    correction version, but published records themselves remain immutable.
    Callers enforce the draft/reviewed/rejected state before using this helper.
    """
    return payroll_run.lifecycle_status in ("preparing", "partially_published", "published")


@router.post("/reviewPayslip", response_model=ReviewPayslipResponse)
def reviewPayslip(
    review_request: ReviewPayslipRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Record Payroll Admin review for a draft without publishing it."""
    payroll_admin = require_payslip_workflow_operator(current_user, db)

    payslip = (
        db.query(nc_payslip)
        .filter(nc_payslip.payslip_code == review_request.payslip_code)
        .with_for_update()
        .first()
    )
    if not payslip:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if payslip.lifecycle_status != "draft":
        raise HTTPException(status_code=409, detail="Only draft payslips can be reviewed")
    if has_newer_payslip_version(db, payslip):
        raise HTTPException(status_code=409, detail="A newer replacement payslip already exists")
    payroll_run = None
    if payslip.payroll_run_code:
        payroll_run = (
            db.query(nc_payroll_run)
            .filter(nc_payroll_run.payroll_run_code == payslip.payroll_run_code)
            .with_for_update()
            .first()
        )
        if not payroll_run or not _allows_payslip_work(payroll_run, payslip):
            raise HTTPException(
                status_code=409,
                detail="Only payslips in an open payroll run can be individually reviewed",
            )

    reviewed_at = datetime.now(timezone.utc)
    payslip.lifecycle_status = "reviewed"
    payslip.reviewed_by = payroll_admin.user_id
    payslip.reviewed_at = reviewed_at
    payslip.updated_by = payroll_admin.user_id
    payslip.updated_at = reviewed_at
    try:
        record_payroll_event(
            db,
            actor_user_id=payroll_admin.user_id,
            action="payslip_reviewed",
            payroll_run_code=payslip.payroll_run_code,
            payslip_code=payslip.payslip_code,
            employee_user_id=payslip.job_code,
            details={"pay_period": payslip.pay_period, "version": payslip.version},
        )
        db.commit()
        db.refresh(payslip)
    except SQLAlchemyError:
        db.rollback()
        raise

    return ReviewPayslipResponse(
        status="success",
        message="Payslip reviewed successfully",
        payslip_code=str(payslip.payslip_code),
        lifecycle_status=payslip.lifecycle_status,
        reviewed_at=payslip.reviewed_at,
    )


@router.post("/rejectPayslip", response_model=RejectPayslipResponse)
def rejectPayslip(
    rejection_request: RejectPayslipRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Reject one current draft and retain a reason before a replacement is made."""
    payroll_admin = require_payslip_workflow_operator(current_user, db)
    payslip = db.query(nc_payslip).filter(
        nc_payslip.payslip_code == rejection_request.payslip_code
    ).with_for_update().first()
    if not payslip:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if payslip.lifecycle_status not in ("draft", "reviewed"):
        raise HTTPException(status_code=409, detail="Only draft or reviewed payslips can be rejected")
    if has_newer_payslip_version(db, payslip):
        raise HTTPException(status_code=409, detail="A newer replacement payslip already exists")
    if not payslip.payroll_run_code:
        raise HTTPException(status_code=409, detail="Only payroll-run payslips can be rejected before publication")
    payroll_run = db.query(nc_payroll_run).filter(
        nc_payroll_run.payroll_run_code == payslip.payroll_run_code
    ).with_for_update().first()
    if not payroll_run or not _allows_payslip_work(payroll_run, payslip):
        raise HTTPException(status_code=409, detail="Only payslips in an open payroll run can be rejected")

    rejected_at = datetime.now(timezone.utc)
    payslip.lifecycle_status = "rejected"
    payslip.rejection_reason = rejection_request.rejection_reason.strip()
    payslip.rejected_by = payroll_admin.user_id
    payslip.rejected_at = rejected_at
    payslip.updated_by = payroll_admin.user_id
    payslip.updated_at = rejected_at
    try:
        record_payroll_event(
            db,
            actor_user_id=payroll_admin.user_id,
            action="payslip_rejected",
            payroll_run_code=payslip.payroll_run_code,
            payslip_code=payslip.payslip_code,
            employee_user_id=payslip.job_code,
            details={"pay_period": payslip.pay_period, "version": payslip.version, "reason": payslip.rejection_reason},
        )
        db.commit()
        db.refresh(payslip)
    except SQLAlchemyError:
        db.rollback()
        raise
    return RejectPayslipResponse(
        status="success", message="Payslip rejected; create a replacement draft after correcting the amounts",
        payslip_code=str(payslip.payslip_code), lifecycle_status=payslip.lifecycle_status,
        rejected_at=payslip.rejected_at,
    )


@router.post("/publishPayslip", response_model=PublishPayslipResponse)
def publishPayslip(
    publish_request: PublishPayslipRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Publish a reviewed payslip so its owner can view and download it."""
    payroll_admin = require_payslip_workflow_operator(current_user, db)

    payslip = (
        db.query(nc_payslip)
        .filter(nc_payslip.payslip_code == publish_request.payslip_code)
        .with_for_update()
        .first()
    )
    if not payslip:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if payslip.lifecycle_status != "reviewed":
        raise HTTPException(status_code=409, detail="Only reviewed payslips can be published")

    if payslip.payroll_run_code:
        payroll_run = (
            db.query(nc_payroll_run)
            .filter(nc_payroll_run.payroll_run_code == payslip.payroll_run_code)
            .with_for_update()
            .first()
        )
        if not payroll_run:
            raise HTTPException(
                status_code=409,
                detail="The payslip is linked to a payroll run that no longer exists",
            )

    verify_payslip_document_available(
        payslip,
        unavailable_detail="Payslip PDF is unavailable for publication",
    )

    published_at = datetime.now(timezone.utc)
    payslip.lifecycle_status = "published"
    payslip.published_by = payroll_admin.user_id
    payslip.published_at = published_at
    payslip.updated_by = payroll_admin.user_id
    payslip.updated_at = published_at
    run_lifecycle_event = None
    if payroll_run and payroll_run.lifecycle_status != "published":
        current_payslips = current_run_payslips_query(
            db, payroll_run.payroll_run_code, lock=True
        ).all()
        has_unresolved_payslip = any(
            item.lifecycle_status != "published" for item in current_payslips
        )
        payroll_run.lifecycle_status = "partially_published" if has_unresolved_payslip else "published"
        if payroll_run.lifecycle_status == "published":
            payroll_run.published_by = payroll_admin.user_id
            payroll_run.published_at = published_at
        payroll_run.updated_by = payroll_admin.user_id
        payroll_run.updated_at = published_at
        run_lifecycle_event = (
            "payroll_run_published"
            if payroll_run.lifecycle_status == "published"
            else "payroll_run_partially_published"
        )
    try:
        notifications = queue_payslip_published_notifications(db, [payslip], payroll_admin.user_id)
        db.flush()
        notification_codes = [str(notification.notification_code) for notification in notifications]
        record_payroll_event(
            db,
            actor_user_id=payroll_admin.user_id,
            action="payslip_published",
            payroll_run_code=payslip.payroll_run_code,
            payslip_code=payslip.payslip_code,
            employee_user_id=payslip.job_code,
            details={"pay_period": payslip.pay_period, "version": payslip.version},
        )
        if run_lifecycle_event:
            record_payroll_event(
                db,
                actor_user_id=payroll_admin.user_id,
                action=run_lifecycle_event,
                payroll_run_code=payroll_run.payroll_run_code,
                details={
                    "published_payslip_count": 1,
                    "lifecycle_status": payroll_run.lifecycle_status,
                    "publication_mode": "individual",
                },
            )
        db.commit()
        db.refresh(payslip)
    except SQLAlchemyError:
        db.rollback()
        raise

    background_tasks.add_task(deliver_notification_emails, notification_codes)

    return PublishPayslipResponse(
        status="success",
        message="Payslip published successfully",
        payslip_code=str(payslip.payslip_code),
        lifecycle_status=payslip.lifecycle_status,
        published_at=payslip.published_at,
    )


def _create_replacement_draft(
    db: Session,
    *,
    source: nc_payslip,
    request,
    payroll_admin,
    event_action: str,
    retain_payroll_run_link: bool,
):
    """Persist a new immutable draft/PDF/line set for a corrected payslip version.

    The superseded payslip PDF is retained for audit; only the new draft's
    stored document is cleaned up if this transaction fails.
    """
    if not source.pay_period or not source.calculation_snapshot:
        raise HTTPException(status_code=409, detail="This legacy payslip has no stored calculation snapshot to replace")
    if has_newer_payslip_version(db, source):
        raise HTTPException(status_code=409, detail="This payslip already has a newer replacement version")
    earning_keys = [line.line_key for line in request.earnings]
    deduction_keys = [line.line_key for line in request.deductions]
    if len(earning_keys + deduction_keys) != len(set(earning_keys + deduction_keys)):
        raise HTTPException(status_code=422, detail="Each correction line key must be unique")

    gross_earnings = sum((line.amount for line in request.earnings), Decimal("0"))
    total_deductions = sum((line.amount for line in request.deductions), Decimal("0"))
    net_pay = gross_earnings - total_deductions
    if net_pay < 0:
        raise HTTPException(status_code=422, detail="Correction deductions cannot exceed correction earnings")
    snapshot = deepcopy(source.calculation_snapshot)
    snapshot["earnings"] = [{"label": line.display_label.strip(), "amount": f"{line.amount:.2f}"} for line in request.earnings]
    snapshot["deductions"] = [{"label": line.display_label.strip(), "amount": f"{line.amount:.2f}"} for line in request.deductions]
    snapshot["totals"] = {
        "gross_earnings": f"{gross_earnings:.2f}",
        "total_deductions": f"{total_deductions:.2f}",
        "net_pay": f"{net_pay:.2f}",
    }
    snapshot.setdefault("meta", {})["corrected_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    replacement = nc_payslip(
        job_code=source.job_code, payslip_name=source.payslip_name,
        payroll_run_code=source.payroll_run_code if retain_payroll_run_link else None,
        pay_period=source.pay_period,
        compensation_code=source.compensation_code, period_start=source.period_start,
        period_end=source.period_end, payment_date=source.payment_date,
        paid_days=source.paid_days, lop_days=source.lop_days,
        gross_earnings=gross_earnings, total_deductions=total_deductions, net_pay=net_pay,
        employee_snapshot=deepcopy(source.employee_snapshot), calculation_snapshot=snapshot,
        lifecycle_status="draft", version=(source.version or 1) + 1,
        correction_reason=request.correction_reason.strip(), supersedes_payslip_code=source.payslip_code,
        created_by=payroll_admin.user_id,
    )
    generated_document = None
    try:
        db.add(replacement)
        db.flush()
        employee_code = _employee_code_for_payslip(db, source)
        generated_document = attach_generated_payslip_pdf(
            replacement,
            snapshot=snapshot,
            pay_period=source.pay_period,
            employee_code=employee_code,
        )
        for index, line in enumerate(request.earnings, start=1):
            db.add(nc_payslip_line(
                payslip_code=replacement.payslip_code, line_type="earning", line_key=line.line_key,
                display_label=line.display_label.strip(), amount=line.amount, display_order=index, source="correction",
            ))
        for index, line in enumerate(request.deductions, start=len(request.earnings) + 1):
            db.add(nc_payslip_line(
                payslip_code=replacement.payslip_code, line_type="deduction", line_key=line.line_key,
                display_label=line.display_label.strip(), amount=line.amount, display_order=index, source="correction",
            ))
        record_payroll_event(
            db, actor_user_id=payroll_admin.user_id, action=event_action,
            payroll_run_code=replacement.payroll_run_code, payslip_code=replacement.payslip_code,
            employee_user_id=replacement.job_code,
            details={
                "pay_period": replacement.pay_period, "version": replacement.version,
                "supersedes_payslip_code": str(source.payslip_code),
                "correction_reason": replacement.correction_reason,
            },
        )
        db.commit()
        db.refresh(replacement)
    except PayslipDocumentStorageError as exc:
        db.rollback()
        delete_stored_payslip_document(generated_document)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SQLAlchemyError:
        db.rollback()
        delete_stored_payslip_document(generated_document)
        raise
    except Exception:
        db.rollback()
        delete_stored_payslip_document(generated_document)
        raise
    return replacement


def _employee_code_for_payslip(db: Session, payslip: nc_payslip) -> str:
    """Resolve the employee code used in Drive folder layout."""
    snapshot = payslip.employee_snapshot if isinstance(payslip.employee_snapshot, dict) else {}
    code = snapshot.get("employee_code")
    if code not in (None, ""):
        return str(code)
    employee = (
        db.query(nc_EmployeeDetails)
        .filter(nc_EmployeeDetails.user_id == payslip.job_code)
        .order_by(nc_EmployeeDetails.employee_code.asc())
        .first()
    )
    if employee is None or employee.employee_code is None:
        raise HTTPException(status_code=409, detail="Employee code is unavailable for payslip storage")
    return str(employee.employee_code)


@router.post("/correctPayslip", response_model=CorrectPayslipResponse, status_code=status.HTTP_201_CREATED)
def correctPayslip(
    correction_request: CorrectPayslipRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Create a draft replacement for the latest published version of one payslip.

    The original published record and PDF are never modified. The corrected
    version goes through the normal review/publish flow, after which employees
    see the corrected version and receive a new notification.
    """
    payroll_admin = require_active_payroll_admin(current_user, db)

    source = (
        db.query(nc_payslip)
        .filter(nc_payslip.payslip_code == correction_request.payslip_code)
        .with_for_update()
        .first()
    )
    if not source:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if source.lifecycle_status != "published":
        raise HTTPException(status_code=409, detail="Only a published payslip can be corrected")
    if not source.payroll_run_code:
        raise HTTPException(status_code=409, detail="This legacy payslip is not linked to a payroll run and cannot be corrected through the current workflow")
    payroll_run = db.query(nc_payroll_run).filter(
        nc_payroll_run.payroll_run_code == source.payroll_run_code
    ).with_for_update().first()
    if not payroll_run or payroll_run.lifecycle_status != "published":
        raise HTTPException(status_code=409, detail="A correction can be created only for a published payroll run")
    replacement = _create_replacement_draft(
        db,
        source=source,
        request=correction_request,
        payroll_admin=payroll_admin,
        event_action="payslip_correction_draft_created",
        retain_payroll_run_link=True,
    )

    return CorrectPayslipResponse(
        status="success",
        message="Corrected payslip draft created successfully; review and publish it to replace the old version",
        superseded_payslip_code=str(source.payslip_code),
        replacement_payslip_code=str(replacement.payslip_code),
        version=replacement.version,
        lifecycle_status=replacement.lifecycle_status,
    )


@router.post(
    "/replaceRejectedPayslip",
    response_model=ReplaceRejectedPayslipResponse,
    status_code=status.HTTP_201_CREATED,
)
def replaceRejectedPayslip(
    replacement_request: ReplaceRejectedPayslipRequest,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    """Create a corrected draft replacement for a rejected pre-publication payslip."""
    payroll_admin = require_active_payroll_admin(current_user, db)
    source = db.query(nc_payslip).filter(
        nc_payslip.payslip_code == replacement_request.payslip_code
    ).with_for_update().first()
    if not source:
        raise HTTPException(status_code=404, detail="Payslip not found")
    if source.lifecycle_status != "rejected":
        raise HTTPException(status_code=409, detail="Only a rejected payslip can be replaced before publication")
    if not source.payroll_run_code:
        raise HTTPException(status_code=409, detail="Only payroll-run payslips can be replaced before publication")
    payroll_run = db.query(nc_payroll_run).filter(
        nc_payroll_run.payroll_run_code == source.payroll_run_code
    ).with_for_update().first()
    if not payroll_run or not _allows_payslip_work(payroll_run, source):
        raise HTTPException(status_code=409, detail="Only payslips in an open payroll run can be replaced")
    replacement = _create_replacement_draft(
        db,
        source=source,
        request=replacement_request,
        payroll_admin=payroll_admin,
        event_action="rejected_payslip_replacement_draft_created",
        retain_payroll_run_link=True,
    )
    return ReplaceRejectedPayslipResponse(
        status="success",
        message="Replacement payslip draft created successfully; review it before batch publication",
        superseded_payslip_code=str(source.payslip_code),
        replacement_payslip_code=str(replacement.payslip_code),
        version=replacement.version,
        lifecycle_status=replacement.lifecycle_status,
    )
