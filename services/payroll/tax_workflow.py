"""Create immutable, salary-only annual tax calculation drafts."""

from decimal import Decimal

from sqlalchemy import func, or_

from models.compensationDetails import nc_CompensationDetails
from models.payroll.payslip_lines import nc_payslip_line
from models.payroll.payslips import nc_payslip
from models.payroll.tax import nc_annual_tax_computation, nc_employee_tax_profile, nc_tax_policy_version
from services.payroll.audit import record_payroll_event
from services.payroll.tds import tds_line_filter
from services.payroll.tax_calculation import calculate_annual_tax_projection, month_start, tax_year_months


def active_tax_policy(db, tax_year: str, tax_regime: str):
    return db.query(nc_tax_policy_version).filter(
        nc_tax_policy_version.country_code == "IN",
        nc_tax_policy_version.jurisdiction_code == "national",
        nc_tax_policy_version.tax_year == tax_year,
        nc_tax_policy_version.tax_regime == tax_regime,
        nc_tax_policy_version.lifecycle_status == "active",
    ).first()


def active_new_regime_policy(db, tax_year: str):
    """Compatibility helper for callers that intentionally default to New."""
    return active_tax_policy(db, tax_year, "new")


def _salary_only_profile(db, *, employee_user_id, tax_year: str, actor_user_id, employment_start_date=None, employment_end_date=None):
    profile = db.query(nc_employee_tax_profile).filter(
        nc_employee_tax_profile.employee_user_id == employee_user_id,
        nc_employee_tax_profile.tax_year == tax_year,
    ).with_for_update().first()
    if profile is None:
        profile = nc_employee_tax_profile(
            employee_user_id=employee_user_id,
            tax_year=tax_year,
            tax_regime="new",
            residency_status="resident",
            employment_start_date=employment_start_date,
            employment_end_date=employment_end_date,
            other_income=Decimal("0"),
            previous_employer_taxable_income=Decimal("0"),
            previous_employer_tds=Decimal("0"),
            declarations={},
            approved_declarations={},
            lifecycle_status="approved",
            approved_by=actor_user_id,
            created_by=actor_user_id,
        )
        db.add(profile)
        db.flush()
    return profile


def create_salary_only_tax_draft(
    db,
    *,
    employee,
    tax_year: str,
    as_of_period: str,
    actor_user_id,
    trigger: str,
    employment_start_date=None,
    employment_end_date=None,
):
    """Create a new draft when both policy and salary setup are available."""
    profile = _salary_only_profile(
        db,
        employee_user_id=employee.user_id,
        tax_year=tax_year,
        actor_user_id=actor_user_id,
        employment_start_date=employment_start_date,
        employment_end_date=employment_end_date,
    )
    policy = active_tax_policy(db, tax_year, profile.tax_regime)
    if policy is None:
        return None
    compensations = db.query(nc_CompensationDetails).filter(
        nc_CompensationDetails.job_code == employee.job_code,
        or_(nc_CompensationDetails.deleted.is_(False), nc_CompensationDetails.deleted.is_(None)),
        nc_CompensationDetails.effective_from.isnot(None),
    ).all()
    # Employee and tax-profile setup may legitimately happen before Payroll
    # Admin enters the first salary structure.  It is not an error and cannot
    # produce a meaningful salary-only tax draft yet.
    if not compensations:
        return None
    periods = tax_year_months(tax_year)
    published = db.query(nc_payslip).filter(
        nc_payslip.job_code == employee.user_id,
        nc_payslip.pay_period.in_(periods),
        nc_payslip.lifecycle_status == "published",
    ).order_by(nc_payslip.pay_period.asc(), nc_payslip.version.desc()).all()
    latest_by_period = {}
    for payslip in published:
        latest_by_period.setdefault(payslip.pay_period, payslip)
    actuals = {period: Decimal(str(payslip.gross_earnings or 0)) for period, payslip in latest_by_period.items()}
    payslip_codes = [payslip.payslip_code for payslip in latest_by_period.values()]
    tds_ytd = sum(
        (Decimal(str(amount or 0)) for (amount,) in db.query(nc_payslip_line.amount).filter(
            nc_payslip_line.payslip_code.in_(payslip_codes), tds_line_filter(nc_payslip_line.line_key)
        ).all()),
        Decimal("0"),
    ) if payslip_codes else Decimal("0")
    projection = calculate_annual_tax_projection(
        tax_year=tax_year,
        as_of_period=as_of_period,
        compensations=compensations,
        actual_earnings_by_period=actuals,
        tds_deducted_ytd=tds_ytd,
        other_income=Decimal("0"),
        previous_employer_taxable_income=Decimal("0"),
        previous_employer_tds=Decimal("0"),
        approved_deduction_total=Decimal("0"),
        policy_rules=policy.rules,
        employment_start_date=profile.employment_start_date,
        employment_end_date=profile.employment_end_date,
    )
    version = (db.query(func.coalesce(func.max(nc_annual_tax_computation.version), 0)).filter(
        nc_annual_tax_computation.employee_user_id == employee.user_id,
        nc_annual_tax_computation.tax_year == tax_year,
    ).scalar() or 0) + 1
    snapshot = {
        "as_of_period": as_of_period,
        "salary_only": True,
        "tax_regime": profile.tax_regime,
        "employment_start_date": profile.employment_start_date.isoformat() if profile.employment_start_date else None,
        "employment_end_date": profile.employment_end_date.isoformat() if profile.employment_end_date else None,
        "monthly_earnings": {period: str(amount) for period, amount in projection.monthly_earnings.items()},
        "actual_earnings_ytd": str(projection.actual_earnings_ytd),
        "projected_earnings_remaining": str(projection.projected_earnings_remaining),
        "tds_application_start_period": as_of_period,
        "policy_rules": policy.rules,
        "tax_breakdown": {
            "slab_tax": str(projection.slab_tax),
            "rebate_amount": str(projection.rebate_amount),
            "surcharge_amount": str(projection.surcharge_amount),
            "cess_amount": str(projection.cess_amount),
            "final_annual_tax": str(projection.projected_annual_tax),
        },
    }
    computation = nc_annual_tax_computation(
        employee_user_id=employee.user_id,
        tax_profile_code=profile.tax_profile_code,
        tax_policy_code=policy.tax_policy_code,
        tax_year=tax_year,
        version=version,
        projected_annual_income=projection.projected_annual_income,
        taxable_income=projection.taxable_income,
        projected_annual_tax=projection.projected_annual_tax,
        tds_deducted_ytd=projection.tds_deducted_ytd,
        remaining_tds=projection.remaining_tds,
        recommended_monthly_tds=projection.recommended_monthly_tds,
        calculation_snapshot=snapshot,
        lifecycle_status="draft",
        created_by=actor_user_id,
    )
    db.add(computation)
    db.flush()
    record_payroll_event(
        db,
        actor_user_id=actor_user_id,
        action="annual_tax_recalculated_automatically" if trigger != "manual" else "annual_tax_calculated",
        employee_user_id=employee.user_id,
        details={"tax_year": tax_year, "version": version, "trigger": trigger},
    )
    return computation


def create_policy_activation_drafts(db, *, policy, actor_user_id) -> tuple[int, int]:
    """Create initial drafts for employees with salary in a newly active FY.

    Salary setup may predate policy approval.  Creating drafts here means the
    normal workflow remains automatic in that case as well.  Employees with no
    salary in this financial year, or incomplete salary history, are skipped;
    their next valid salary save will create the draft automatically.
    """
    from models.employeeDetails import nc_EmployeeDetails

    periods = tax_year_months(policy.tax_year)
    first_month = month_start(periods[0])
    last_month = month_start(periods[-1])
    created = skipped = 0
    employees = db.query(nc_EmployeeDetails).filter(
        or_(nc_EmployeeDetails.deleted.is_(False), nc_EmployeeDetails.deleted.is_(None)),
    ).all()
    for employee in employees:
        existing_profile = db.query(nc_employee_tax_profile).filter(
            nc_employee_tax_profile.employee_user_id == employee.user_id,
            nc_employee_tax_profile.tax_year == policy.tax_year,
        ).first()
        # An employee without a choice defaults to New Regime. An Old Regime
        # policy therefore creates drafts only for employees who selected it.
        if existing_profile and existing_profile.tax_regime != policy.tax_regime:
            continue
        if existing_profile is None and policy.tax_regime != "new":
            continue
        has_salary = db.query(nc_CompensationDetails.tid).filter(
            nc_CompensationDetails.job_code == employee.job_code,
            or_(nc_CompensationDetails.deleted.is_(False), nc_CompensationDetails.deleted.is_(None)),
            nc_CompensationDetails.effective_from.isnot(None),
            nc_CompensationDetails.effective_from <= last_month,
        ).first()
        if not has_salary:
            continue
        try:
            draft = create_salary_only_tax_draft(
                db,
                employee=employee,
                tax_year=policy.tax_year,
                as_of_period=periods[0],
                actor_user_id=actor_user_id,
                trigger="tax_policy_activated",
            )
            if draft:
                created += 1
        except ValueError:
            # Incomplete effective-dated salary is a data-set-up issue, not a
            # reason to prevent Finance from approving a tax policy.
            skipped += 1
    return created, skipped
