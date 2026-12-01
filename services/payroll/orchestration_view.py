"""Employment Payslips orchestration: snapshot + one-click workflow actions.

Flow for one pay period:

    run created -> PDFs generated -> reviewed/approved -> published -> emailed -> complete

``orchestration_snapshot`` reads everything the Super Admin screen shows.
``generate_for_period`` and ``approve_and_publish`` drive the flow with the
same services the Payroll Admin endpoints use, so audit events, PDF
generation, publication checks and notifications stay identical.
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from models.payroll.audit import nc_payroll_audit_event
from models.payroll.notifications import nc_payroll_notification
from models.payroll.payslip_lines import nc_payslip_line
from models.payroll.payslips import nc_payslip
from models.payroll.runs import nc_payroll_run
from models.user import nc_user
from schemas.payroll.runs import CalculatePayrollRunRequest
from services.payroll.audit import record_payroll_event
from services.payroll.calculation import calculate_payroll_run, eligible_payroll_employee_query
from services.payroll.masking import admin_may_view_amounts, mask_amount
from services.payroll.payslip_versions import has_newer_payslip_version, latest_payslip_version_filter
from services.payroll.workflow import payroll_run_completeness, publish_payroll_run

STAGES = ("created", "generated", "reviewed", "published", "emailed", "completed")
OPEN_RUN_STATES = ("preparing", "partially_published", "published")


def build_stages(
    *, run_status: str, created_at, published_at, expected: int, counts: dict, email_counts: dict | None = None
) -> list[dict]:
    """Pure stage derivation so it can be tested without a database."""
    email_counts = email_counts or {}
    total = sum(counts.values())
    reviewed = counts.get("reviewed", 0) + counts.get("published", 0)
    published = counts.get("published", 0)
    rejected = counts.get("rejected", 0)
    target = max(expected, total)
    sent = email_counts.get("sent", 0)
    failed = email_counts.get("failed", 0)
    email_off = email_counts.get("not_configured", 0)

    def state(done: bool, started: bool) -> str:
        return "done" if done else ("active" if started else "pending")

    generated_done = total > 0 and total >= target
    reviewed_done = total > 0 and reviewed >= total and rejected == 0
    published_done = total > 0 and published >= total
    emailed_done = published > 0 and sent >= published
    emailed_state = "attention" if (failed or email_off) else state(emailed_done, sent > 0)
    completed = run_status == "published" and published_done and published >= target and emailed_done
    return [
        {"key": "created", "label": "Run created", "state": "done", "count": None, "total": None, "at": created_at},
        {"key": "generated", "label": "PDFs generated", "state": state(generated_done, total > 0),
         "count": total, "total": target, "at": None},
        {"key": "reviewed", "label": "Reviewed & approved", "state": "attention" if rejected else state(reviewed_done, reviewed > 0),
         "count": reviewed, "total": total, "at": None, "rejected": rejected},
        {"key": "published", "label": "Published", "state": state(published_done, published > 0),
         "count": published, "total": total, "at": published_at},
        {"key": "emailed", "label": "Emails sent", "state": emailed_state,
         "count": sent, "total": published, "at": None, "failed": failed, "not_configured": email_off},
        {"key": "completed", "label": "Completed", "state": "done" if completed else "pending",
         "count": None, "total": None, "at": published_at if completed else None},
    ]


def _status_counts(db, run_code) -> dict:
    return dict(
        db.query(nc_payslip.lifecycle_status, func.count(nc_payslip.payslip_code))
        .filter(nc_payslip.payroll_run_code == run_code, latest_payslip_version_filter())
        .group_by(nc_payslip.lifecycle_status)
        .all()
    )


def _run_item(run) -> dict:
    return {"payroll_run_code": str(run.payroll_run_code), "pay_period": run.pay_period,
            "lifecycle_status": run.lifecycle_status, "created_at": run.created_at,
            "published_at": run.published_at}


def _eligible_employees(db) -> list:
    return eligible_payroll_employee_query(db).with_entities(nc_user).distinct().all()


def orchestration_snapshot(db, *, payroll_run_code=None, payslip_limit: int = 200) -> dict:
    runs = db.query(nc_payroll_run).order_by(nc_payroll_run.pay_period.desc()).limit(12).all()
    eligible = _eligible_employees(db)
    base = {
        "runs": [_run_item(r) for r in runs],
        "eligible_employee_count": len(eligible),
        "eligible_employees": [
            {"user_id": str(u.user_id), "name": " ".join(filter(None, [u.firstName, u.lastName])), "email": u.emailID}
            for u in sorted(eligible, key=lambda u: (u.firstName or "", u.lastName or ""))
        ],
    }
    selected = None
    if payroll_run_code:
        selected = next((r for r in runs if str(r.payroll_run_code) == str(payroll_run_code)), None)
        if selected is None:
            selected = db.query(nc_payroll_run).filter(nc_payroll_run.payroll_run_code == payroll_run_code).first()
    elif runs:
        selected = runs[0]
    if selected is None:
        return {**base, "run": None, "stages": [], "counts": {}, "email_counts": {},
                "expected_employee_count": len(eligible), "missing_employee_count": len(eligible),
                "payslips": [], "activity": []}

    counts = _status_counts(db, selected.payroll_run_code)
    completeness = payroll_run_completeness(db, payroll_run=selected, missing_basis="published", offset=0, limit=1)
    expected = int(completeness["expected_employee_count"])

    rows = (
        db.query(nc_payslip, nc_user)
        .join(nc_user, nc_user.user_id == nc_payslip.job_code)
        .filter(nc_payslip.payroll_run_code == selected.payroll_run_code, latest_payslip_version_filter())
        .order_by(nc_user.firstName.asc())
        .limit(payslip_limit)
        .all()
    )
    codes = [p.payslip_code for p, _ in rows]
    lines: dict = {}
    if codes:
        for line in db.query(nc_payslip_line).filter(nc_payslip_line.payslip_code.in_(codes)).all():
            lines.setdefault(line.payslip_code, {})[line.line_key] = line.amount
    emails = {}
    if codes:
        for n in db.query(nc_payroll_notification).filter(
            nc_payroll_notification.resource_code.in_(codes),
            nc_payroll_notification.notification_type == "payslip_published",
        ).all():
            emails[n.resource_code] = n
    email_counts: dict = {}
    for n in emails.values():
        email_counts[n.email_delivery_status] = email_counts.get(n.email_delivery_status, 0) + 1

    def component(code, *keys):
        found = lines.get(code, {})
        for key in keys:
            if key in found:
                return found[key]
        return None

    events = (
        db.query(nc_payroll_audit_event, nc_user)
        .outerjoin(nc_user, nc_user.user_id == nc_payroll_audit_event.actor_user_id)
        .filter(nc_payroll_audit_event.payroll_run_code == selected.payroll_run_code)
        .order_by(nc_payroll_audit_event.created_at.desc())
        .limit(30)
        .all()
    )
    return {
        **base,
        "run": _run_item(selected),
        "stages": build_stages(run_status=selected.lifecycle_status, created_at=selected.created_at,
                               published_at=selected.published_at, expected=expected, counts=counts,
                               email_counts=email_counts),
        "counts": {k: int(counts.get(k, 0)) for k in ("draft", "reviewed", "rejected", "published")},
        "email_counts": email_counts,
        "expected_employee_count": expected,
        "missing_employee_count": int(completeness["missing_employee_count"]),
        "payslips": [
            {
                "payslip_code": str(p.payslip_code),
                "employee_name": " ".join(filter(None, [u.firstName, u.lastName])) or "Employee",
                "email": u.emailID,
                **_sheet_amounts(
                    p,
                    basic=component(p.payslip_code, "basic", "basic_salary"),
                    hra=component(p.payslip_code, "hra"),
                    special_allowance=component(p.payslip_code, "special_allowance"),
                ),
                "paid_days": p.paid_days,
                "lop_days": p.lop_days,
                "lifecycle_status": p.lifecycle_status,
                "rejection_reason": p.rejection_reason,
                "email_status": emails[p.payslip_code].email_delivery_status if p.payslip_code in emails else None,
                "email_sent_at": emails[p.payslip_code].email_sent_at if p.payslip_code in emails else None,
                "email_error": emails[p.payslip_code].email_last_error if p.payslip_code in emails else None,
            }
            for p, u in rows
        ],
        "activity": [
            {
                "action": e.action,
                "created_at": e.created_at,
                "details": e.details or {},
                "actor": (" ".join(filter(None, [a.firstName, a.lastName])) if a is not None else None),
            }
            for e, a in events
        ],
    }


def _sheet_amounts(payslip, **components) -> dict:
    """Salary figures for the generation sheet.

    Real while the payslip is still under review (draft, reviewed, rejected);
    masked once it is published, because published figures belong to the
    employee alone. Same rule as the Payroll Admin review queue.
    """
    amounts = {
        **components,
        "gross_earnings": payslip.gross_earnings,
        "total_deductions": payslip.total_deductions,
        "net_pay": payslip.net_pay,
    }
    if admin_may_view_amounts(payslip):
        return {**amounts, "amounts_masked": False}
    return {**{key: mask_amount(value) for key, value in amounts.items()}, "amounts_masked": True}


def generate_for_period(db, *, actor, pay_period: str, payment_date=None) -> dict:
    """Create the month's run if needed, then generate draft payslips + PDFs."""
    run = db.query(nc_payroll_run).filter(nc_payroll_run.pay_period == pay_period).with_for_update().first()
    if run is None:
        run = nc_payroll_run(pay_period=pay_period, lifecycle_status="preparing", created_by=actor.user_id)
        try:
            db.add(run)
            db.flush()
            record_payroll_event(db, actor_user_id=actor.user_id, action="payroll_run_created",
                                 payroll_run_code=run.payroll_run_code, details={"pay_period": pay_period})
            db.commit()
            db.refresh(run)
        except IntegrityError:
            db.rollback()
            run = db.query(nc_payroll_run).filter(nc_payroll_run.pay_period == pay_period).first()
        except SQLAlchemyError:
            db.rollback()
            raise
        run = db.query(nc_payroll_run).filter(
            nc_payroll_run.payroll_run_code == run.payroll_run_code
        ).with_for_update().first()
    if run.lifecycle_status not in OPEN_RUN_STATES:
        raise HTTPException(status_code=409, detail="This payroll run cannot accept payslips")

    existing = {row[0] for row in db.query(nc_payslip.job_code).filter(
        nc_payslip.payroll_run_code == run.payroll_run_code).all()}
    missing = [u.user_id for u in _eligible_employees(db) if u.user_id not in existing]
    if not missing:
        db.rollback()
        return {"payroll_run_code": str(run.payroll_run_code), "pay_period": run.pay_period,
                "generated_payslip_count": 0, "skipped_employees": [],
                "message": "Every eligible employee already has a payslip for this period"}
    request = CalculatePayrollRunRequest(
        payroll_run_code=run.payroll_run_code,
        payment_date=payment_date,
        employee_user_ids=missing if existing else None,
    )
    result = calculate_payroll_run(db, payroll_run=run, payroll_admin=actor, calculation_request=request)
    return {"payroll_run_code": str(run.payroll_run_code), "pay_period": run.pay_period,
            "generated_payslip_count": result.generated_payslip_count,
            "skipped_employees": result.skipped_employees,
            "message": "Draft payslips and PDFs generated"}


def approve_and_publish(db, *, actor, payroll_run_code, payslip_codes=None) -> tuple[dict, list[str]]:
    """Approve the selected drafts (default: all) and publish every approved payslip.

    Returns the response body and the notification codes whose emails the
    caller sends after the commit.
    """
    run = db.query(nc_payroll_run).filter(
        nc_payroll_run.payroll_run_code == payroll_run_code).with_for_update().first()
    if run is None:
        raise HTTPException(status_code=404, detail="Payroll run not found")
    if run.lifecycle_status not in OPEN_RUN_STATES:
        raise HTTPException(status_code=409, detail="This payroll run cannot publish payslips")

    query = db.query(nc_payslip).filter(
        nc_payslip.payroll_run_code == run.payroll_run_code,
        nc_payslip.lifecycle_status == "draft",
    )
    if payslip_codes:
        query = query.filter(nc_payslip.payslip_code.in_(payslip_codes))
    now = datetime.now(timezone.utc)
    approved = 0
    try:
        for payslip in query.with_for_update().all():
            if has_newer_payslip_version(db, payslip):
                continue
            payslip.lifecycle_status = "reviewed"
            payslip.reviewed_by = actor.user_id
            payslip.reviewed_at = now
            payslip.updated_by = actor.user_id
            payslip.updated_at = now
            record_payroll_event(db, actor_user_id=actor.user_id, action="payslip_reviewed",
                                 payroll_run_code=run.payroll_run_code, payslip_code=payslip.payslip_code,
                                 employee_user_id=payslip.job_code,
                                 details={"pay_period": payslip.pay_period, "version": payslip.version,
                                          "via": "orchestration"})
            approved += 1
        db.flush()
    except SQLAlchemyError:
        db.rollback()
        raise
    payslips, notification_codes, published_at = publish_payroll_run(db, payroll_run=run, payroll_admin=actor)
    return (
        {"payroll_run_code": str(run.payroll_run_code), "pay_period": run.pay_period,
         "approved_count": approved, "published_count": len(payslips),
         "lifecycle_status": run.lifecycle_status, "published_at": published_at},
        notification_codes,
    )
