"""Create draft payslips from effective employee compensation."""

from datetime import datetime, timezone
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import os

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.exc import SQLAlchemyError

from models.bankDetails import nc_BankDetails
from models.compensationDetails import nc_CompensationDetails
from models.employeeDetails import nc_EmployeeDetails
from models.jobDetails import nc_job_role
from models.payroll.runs import nc_payroll_run
from models.payroll.payslips import nc_payslip
from models.payroll.payslip_lines import nc_payslip_line
from models.payroll.tax import nc_annual_tax_computation, nc_employee_tax_profile, nc_tax_policy_version
from models.user import nc_user
from services.payroll.calculation_rules import (
    calculate_basic_salary,
    earnings_proration_factor,
    pay_period_dates,
    payable_days_for_period,
)
from services.payroll.audit import record_payroll_event
from services.payroll.tds import tds_line_filter
from services.payroll.payslip_documents import (
    attach_generated_payslip_pdf,
    delete_stored_payslip_document,
)
from services.payroll.storage.types import PayslipDocumentStorageError
from services.payroll.tax_calculation import tax_year_for_period, tax_year_months


NO_LOP_DAYS = Decimal("0")


@dataclass(frozen=True)
class PayrollCalculationResult:
    generated_payslip_count: int
    skipped_employees: list[dict[str, str]]


def _published_tax_tds_by_employee(db, *, employee_ids, pay_period: str) -> tuple[dict, set]:
    """Resolve approved monthly TDS when an annual tax policy is active.

    An active policy opts the financial year into the annual-tax workflow.
    Payroll cannot silently revert to a manually entered compensation TDS for
    an employee who has no published computation in that situation.
    """
    tax_year = tax_year_for_period(pay_period)
    active_policies = db.query(nc_tax_policy_version.tax_policy_code).filter(
        nc_tax_policy_version.country_code == "IN",
        nc_tax_policy_version.jurisdiction_code == "national",
        nc_tax_policy_version.tax_year == tax_year,
        nc_tax_policy_version.lifecycle_status == "active",
    ).all()
    if not active_policies:
        raise HTTPException(
            status_code=409,
            detail=(
                "An active annual tax policy is required before payroll can be calculated. "
                "Create and activate the policy for this financial year first."
            ),
        )
    active_policy_codes = {policy_code for (policy_code,) in active_policies}
    computations = db.query(nc_annual_tax_computation).filter(
        nc_annual_tax_computation.employee_user_id.in_(employee_ids),
        nc_annual_tax_computation.tax_year == tax_year,
        nc_annual_tax_computation.lifecycle_status == "published",
        nc_annual_tax_computation.tax_policy_code.in_(active_policy_codes),
    ).order_by(nc_annual_tax_computation.version.desc()).all()
    selected = {}
    for computation in computations:
        start_period = (computation.calculation_snapshot or {}).get("tds_application_start_period")
        if start_period and start_period <= pay_period:
            selected.setdefault(computation.employee_user_id, computation)
    missing = set(employee_ids) - set(selected)
    periods = tax_year_months(tax_year)
    earlier_periods = [period for period in periods if period < pay_period]
    historical_payslips = db.query(nc_payslip).filter(
        nc_payslip.job_code.in_(employee_ids),
        nc_payslip.pay_period.in_(earlier_periods),
        nc_payslip.lifecycle_status == "published",
    ).order_by(nc_payslip.job_code, nc_payslip.pay_period, nc_payslip.version.desc()).all()
    latest_payslip_by_employee_period = {}
    for payslip in historical_payslips:
        latest_payslip_by_employee_period.setdefault((payslip.job_code, payslip.pay_period), payslip)
    latest_payslip_codes = [payslip.payslip_code for payslip in latest_payslip_by_employee_period.values()]
    paid_tds_by_payslip = {
        payslip_code: Decimal(str(amount or 0))
        for payslip_code, amount in db.query(nc_payslip_line.payslip_code, nc_payslip_line.amount).filter(
            nc_payslip_line.payslip_code.in_(latest_payslip_codes),
            tds_line_filter(nc_payslip_line.line_key),
        ).all()
    } if latest_payslip_codes else {}
    paid_tds_by_employee = {}
    for (employee_id, _), payslip in latest_payslip_by_employee_period.items():
        paid_tds_by_employee[employee_id] = paid_tds_by_employee.get(employee_id, Decimal("0")) + paid_tds_by_payslip.get(payslip.payslip_code, Decimal("0"))

    calculated = {}
    for employee_id, computation in selected.items():
        snapshot = computation.calculation_snapshot or {}
        application_start = snapshot.get("tds_application_start_period") or pay_period
        salary_months = snapshot.get("monthly_earnings") or {}
        remaining_months = [
            period for period in periods
            if period >= pay_period
            and period >= application_start
            and Decimal(str(salary_months.get(period, 0))) > 0
        ]
        if not remaining_months:
            calculated[employee_id] = Decimal("0")
            continue
        # Always use the exact remaining annual liability. This makes the
        # final payroll month absorb any one-paise rounding difference rather
        # than over- or under-deducting tax across the financial year.
        exact_remaining = max(
            Decimal("0"),
            Decimal(str(computation.projected_annual_tax)) - paid_tds_by_employee.get(employee_id, Decimal("0")),
        )
        calculated[employee_id] = (exact_remaining / len(remaining_months)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return calculated, missing


def eligible_payroll_employee_query(db):
    """Return active employee accounts that have an active employee profile."""
    return (
        db.query(nc_user, nc_EmployeeDetails)
        .join(nc_EmployeeDetails, nc_EmployeeDetails.user_id == nc_user.user_id)
        .filter(
            nc_user.accessLevel.in_((1, 5)),
            nc_user.status == 1,
            nc_user.deleted.is_(False),
            nc_EmployeeDetails.deleted.is_(False),
        )
    )


def _display_name(employee: nc_EmployeeDetails, user: nc_user) -> str:
    return employee.full_name or " ".join(
        item for item in (employee.first_name, employee.middle_name, employee.last_name) if item
    ) or " ".join(item for item in (user.firstName, user.lastName) if item) or "Employee"


def _snapshot_amount(value: Decimal) -> str:
    return f"{value:.2f}"


def _build_snapshot(
    *,
    payroll_run: nc_payroll_run,
    employee: nc_EmployeeDetails,
    user: nc_user,
    bank: nc_BankDetails | None,
    job: nc_job_role | None,
    period_start,
    period_end,
    payment_date,
    paid_days: Decimal,
    earnings: list[dict],
    deductions: list[dict],
    employer_contributions: list[dict],
    gross_earnings: Decimal,
    total_deductions: Decimal,
    net_pay: Decimal,
) -> dict:
    account_number = (bank.accountNumber or "").strip() if bank else ""
    masked_account = f"XXXX-{account_number[-4:]}" if account_number else "N/A"
    return {
        "employer": {
            "name": os.getenv("PAYROLL_EMPLOYER_NAME", "Bespoke Technology Co"),
            "address_lines": [
                line.strip()
                for line in os.getenv("PAYROLL_EMPLOYER_ADDRESS", "Bengaluru, Karnataka|India").split("|")
                if line.strip()
            ],
        },
        "employee": {
            "full_name": _display_name(employee, user),
            "employee_code": str(employee.employee_code),
            "department": "N/A",
            "designation": job.job_role if job and job.job_role else "N/A",
            "location": os.getenv("PAYROLL_DEFAULT_LOCATION", "N/A"),
            "pan": bank.pan_number if bank and bank.pan_number else "N/A",
            "uan": bank.uan_number if bank and bank.uan_number else "N/A",
            "bank_name": bank.bankName if bank and bank.bankName else "N/A",
            "bank_account_masked": masked_account,
        },
        "period": {
            "label": payroll_run.pay_period,
            "start_date": period_start.isoformat(),
            "end_date": period_end.isoformat(),
            "paid_days": str(paid_days),
            "lop_days": str(NO_LOP_DAYS),
            "payment_date": payment_date.isoformat(),
        },
        "earnings": [{"label": row["label"], "amount": _snapshot_amount(row["amount"])} for row in earnings],
        "deductions": [{"label": row["label"], "amount": _snapshot_amount(row["amount"])} for row in deductions],
        "employer_contributions": [
            {"label": row["label"], "amount": _snapshot_amount(row["amount"])}
            for row in employer_contributions
        ],
        "totals": {
            "gross_earnings": _snapshot_amount(gross_earnings),
            "total_deductions": _snapshot_amount(total_deductions),
            "net_pay": _snapshot_amount(net_pay),
        },
        "meta": {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")},
    }


def calculate_payroll_run(db, *, payroll_run: nc_payroll_run, payroll_admin, calculation_request) -> PayrollCalculationResult:
    """Create new draft payslips without mutating existing monthly records.

    Payroll setup often happens gradually.  A repeated calculation therefore
    creates drafts only for ready employees who do not already have a payslip
    for the month; it never recalculates or overwrites a prior draft, reviewed,
    rejected, or published slip.
    """
    period_start, period_end = pay_period_dates(payroll_run.pay_period)
    payment_date = calculation_request.payment_date or period_end
    if not period_start <= payment_date <= period_end:
        raise HTTPException(status_code=422, detail="Payment date must fall inside the payroll pay period")

    requested_ids = set(calculation_request.employee_user_ids or [])
    eligible_employees = eligible_payroll_employee_query(db).order_by(nc_EmployeeDetails.employee_code.asc()).all()
    if not eligible_employees:
        raise HTTPException(status_code=409, detail="No active employees with employee details are available for this payroll run")

    eligible_by_id = {user.user_id: (user, employee) for user, employee in eligible_employees}
    skipped_employees: list[dict[str, str]] = []
    if requested_ids:
        for employee_id in sorted(requested_ids - set(eligible_by_id), key=str):
            skipped_employees.append({"employee_user_id": str(employee_id), "reason": "Employee is not active or has no employee profile"})
        employees = [eligible_by_id[employee_id] for employee_id in requested_ids if employee_id in eligible_by_id]
    else:
        employees = eligible_employees

    existing_employee_ids = {
        employee_id
        for (employee_id,) in db.query(nc_payslip.job_code).filter(
            nc_payslip.job_code.in_([user.user_id for user, _ in employees]),
            nc_payslip.pay_period == payroll_run.pay_period,
        ).all()
    } if employees else set()
    candidates = []
    for user, employee in employees:
        if user.user_id in existing_employee_ids:
            skipped_employees.append({"employee_user_id": str(user.user_id), "reason": "A payslip already exists for this pay period"})
        else:
            candidates.append((user, employee))

    if not candidates:
        return PayrollCalculationResult(generated_payslip_count=0, skipped_employees=skipped_employees)

    candidate_ids = [user.user_id for user, _ in candidates]
    tax_year = tax_year_for_period(payroll_run.pay_period)
    tax_profiles = {
        profile.employee_user_id: profile
        for profile in db.query(nc_employee_tax_profile).filter(
            nc_employee_tax_profile.employee_user_id.in_(candidate_ids),
            nc_employee_tax_profile.tax_year == tax_year,
            nc_employee_tax_profile.lifecycle_status == "approved",
        ).all()
    }

    job_codes = [employee.job_code for _, employee in candidates]
    compensation_candidates: dict = {}
    for compensation in db.query(nc_CompensationDetails).filter(
        nc_CompensationDetails.job_code.in_(job_codes),
        nc_CompensationDetails.deleted.is_(False),
        nc_CompensationDetails.effective_from <= period_end,
        or_(nc_CompensationDetails.effective_to.is_(None), nc_CompensationDetails.effective_to >= period_start),
    ).order_by(nc_CompensationDetails.effective_from.desc()).all():
        compensation_candidates.setdefault(compensation.job_code, compensation)

    tax_tds_by_employee, employees_without_published_tax = _published_tax_tds_by_employee(
        db, employee_ids=candidate_ids, pay_period=payroll_run.pay_period
    )
    ready_employees = []
    for user, employee in candidates:
        profile = tax_profiles.get(user.user_id)
        if not profile:
            skipped_employees.append({"employee_user_id": str(user.user_id), "reason": "An approved employment and tax profile is required"})
            continue
        if user.user_id in employees_without_published_tax:
            skipped_employees.append({"employee_user_id": str(user.user_id), "reason": "A published annual tax computation is required"})
            continue
        compensation = compensation_candidates.get(employee.job_code)
        if not compensation:
            skipped_employees.append({"employee_user_id": str(user.user_id), "reason": "No effective salary structure exists for this pay period"})
            continue
        paid_days = payable_days_for_period(
            payroll_run.pay_period,
            employment_start_date=profile.employment_start_date,
            employment_end_date=profile.employment_end_date,
        )
        if paid_days == 0:
            skipped_employees.append({"employee_user_id": str(user.user_id), "reason": "Employee is not employed during this pay period"})
            continue
        if compensation.effective_from > period_start and profile.employment_start_date != compensation.effective_from:
            skipped_employees.append({"employee_user_id": str(user.user_id), "reason": "Initial salary effective date does not match employment start date"})
            continue
        ready_employees.append((user, employee, profile, compensation, paid_days))

    if not ready_employees:
        return PayrollCalculationResult(generated_payslip_count=0, skipped_employees=skipped_employees)

    ready_job_codes = [employee.job_code for _, employee, _, _, _ in ready_employees]
    bank_by_job = {bank.job_code: bank for bank in db.query(nc_BankDetails).filter(nc_BankDetails.job_code.in_(ready_job_codes)).all()}
    job_by_job = {job.job_code: job for job in db.query(nc_job_role).filter(nc_job_role.job_code.in_(ready_job_codes)).all()}
    generated_documents = []
    try:
        for user, employee, _, compensation, paid_days in ready_employees:
            earnings, deductions, gross_earnings, total_deductions, net_pay = calculate_basic_salary(
                basic_salary=compensation.basic_salary,
                hra=compensation.hra,
                special_allowance=compensation.special_allowance,
                regular_bonus=compensation.bonus,
                pf_applicable=compensation.pf_applicable,
                pf=compensation.pf,
                professional_tax=compensation.professional_tax,
                tds=tax_tds_by_employee[user.user_id],
                tds_source="annual_tax_computation",
                earnings_proration=earnings_proration_factor(paid_days),
            )
            employer_contributions = []
            if compensation.pf_applicable and Decimal(str(compensation.employer_pf or 0)) > 0:
                employer_contributions.append({"label": "PF (Employer)", "amount": Decimal(str(compensation.employer_pf))})
            payslip = nc_payslip(
                job_code=user.user_id,
                payslip_name=f"Payslip {payroll_run.pay_period}",
                payroll_run_code=payroll_run.payroll_run_code,
                pay_period=payroll_run.pay_period,
                compensation_code=compensation.tid,
                period_start=period_start,
                period_end=period_end,
                payment_date=payment_date,
                paid_days=paid_days,
                lop_days=NO_LOP_DAYS,
                gross_earnings=gross_earnings,
                total_deductions=total_deductions,
                net_pay=net_pay,
                lifecycle_status="draft",
                version=1,
                created_by=payroll_admin.user_id,
            )
            snapshot = _build_snapshot(
                payroll_run=payroll_run,
                employee=employee,
                user=user,
                bank=bank_by_job.get(employee.job_code),
                job=job_by_job.get(employee.job_code),
                period_start=period_start,
                period_end=period_end,
                payment_date=payment_date,
                paid_days=paid_days,
                earnings=earnings,
                deductions=deductions,
                employer_contributions=employer_contributions,
                gross_earnings=gross_earnings,
                total_deductions=total_deductions,
                net_pay=net_pay,
            )
            payslip.employee_snapshot = snapshot["employee"]
            payslip.calculation_snapshot = snapshot
            db.add(payslip)
            db.flush()
            stored = attach_generated_payslip_pdf(
                payslip,
                snapshot=snapshot,
                pay_period=payroll_run.pay_period,
                employee_code=employee.employee_code,
            )
            generated_documents.append(stored)
            for index, (line_type, row) in enumerate(
                [("earning", row) for row in earnings] + [("deduction", row) for row in deductions], start=1
            ):
                db.add(nc_payslip_line(
                    payslip_code=payslip.payslip_code,
                    line_type=line_type,
                    line_key=row["line_key"],
                    display_label=row["label"],
                    amount=row["amount"],
                    display_order=index,
                    source=row["source"],
                ))
        added_after_publication = payroll_run.lifecycle_status == "published"
        record_payroll_event(
            db,
            actor_user_id=payroll_admin.user_id,
            action=("employees_added_to_published_payroll" if added_after_publication else "payroll_run_calculated"),
            payroll_run_code=payroll_run.payroll_run_code,
            details={
                "pay_period": payroll_run.pay_period,
                "generated_payslip_count": len(ready_employees),
                "skipped_employee_count": len(skipped_employees),
                "employee_user_ids": [str(user.user_id) for user, *_ in ready_employees],
            },
        )
        db.commit()
    except PayslipDocumentStorageError as exc:
        db.rollback()
        for stored in generated_documents:
            delete_stored_payslip_document(stored)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, SQLAlchemyError) as exc:
        db.rollback()
        for stored in generated_documents:
            delete_stored_payslip_document(stored)
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=422, detail=str(exc))
        raise
    except Exception:
        db.rollback()
        for stored in generated_documents:
            delete_stored_payslip_document(stored)
        raise
    return PayrollCalculationResult(generated_payslip_count=len(ready_employees), skipped_employees=skipped_employees)
