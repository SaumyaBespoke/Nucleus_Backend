"""Policy-driven annual income-tax projection for payroll.

This module intentionally contains no India tax slabs. Payroll Admin-approved,
effective-dated policy data supplies the legal values for each tax year.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from services.payroll.calculation_rules import earnings_proration_factor, payable_days_for_period


MONEY = Decimal("0.01")


@dataclass(frozen=True)
class TaxProjection:
    tax_year: str
    actual_earnings_ytd: Decimal
    projected_earnings_remaining: Decimal
    projected_annual_income: Decimal
    taxable_income: Decimal
    projected_annual_tax: Decimal
    slab_tax: Decimal
    rebate_amount: Decimal
    surcharge_amount: Decimal
    cess_amount: Decimal
    tds_deducted_ytd: Decimal
    remaining_tds: Decimal
    remaining_payroll_months: int
    recommended_monthly_tds: Decimal
    current_annualised_salary: Decimal
    monthly_earnings: dict[str, Decimal]


def as_money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(MONEY, rounding=ROUND_HALF_UP)


def tax_year_months(tax_year: str) -> list[str]:
    """Return April-to-March payroll periods for a tax year such as 2026-27."""
    match = re.fullmatch(r"(\d{4})-(\d{2})", tax_year)
    if not match or int(match.group(2)) != (int(match.group(1)) + 1) % 100:
        raise ValueError("tax_year must use FY format YYYY-YY, for example 2026-27")
    start_year = int(match.group(1))
    return [f"{start_year}-{month:02d}" for month in range(4, 13)] + [
        f"{start_year + 1}-{month:02d}" for month in range(1, 4)
    ]


def tax_year_for_period(pay_period: str) -> str:
    """Return the April-to-March financial year containing YYYY-MM."""
    year, month = (int(value) for value in pay_period.split("-"))
    return f"{year}-{(year + 1) % 100:02d}" if month >= 4 else f"{year - 1}-{year % 100:02d}"


def month_start(pay_period: str) -> date:
    year, month = (int(value) for value in pay_period.split("-"))
    return date(year, month, 1)


def month_end(pay_period: str) -> date:
    start = month_start(pay_period)
    if start.month == 12:
        return date(start.year + 1, 1, 1) - date.resolution
    return date(start.year, start.month + 1, 1) - date.resolution


def is_employed_for_period(pay_period: str, employment_start_date: date | None, employment_end_date: date | None) -> bool:
    """Return whether an employee is employed for any part of a payroll month."""
    return not (
        (employment_start_date and month_end(pay_period) < employment_start_date)
        or (employment_end_date and month_start(pay_period) > employment_end_date)
    )


def compensation_monthly_earnings(compensation) -> Decimal:
    """Return taxable monthly salary forecast from one compensation version.

    PF/PT/TDS are deductions, and annual CTC can include employer costs, so
    neither is included in projected taxable salary.
    """
    return sum(
        (
            as_money(compensation.basic_salary),
            as_money(compensation.hra),
            as_money(compensation.special_allowance),
            as_money(compensation.bonus),
        ),
        Decimal("0"),
    )


def compensation_for_month(compensations, pay_period: str, *, allow_before_first_version: bool = False):
    applicable = [
        item for item in compensations
        if item.effective_from and item.effective_from <= month_start(pay_period)
        and (item.effective_to is None or item.effective_to >= month_start(pay_period))
    ]
    if not applicable:
        first_effective_date = min((item.effective_from for item in compensations if item.effective_from), default=None)
        # An employee's first salary structure may begin on their actual
        # joining date.  Use it for that partial month; the caller applies the
        # 30-day employment proration.
        if (
            allow_before_first_version
            and first_effective_date
            and month_start(pay_period) <= first_effective_date <= month_end(pay_period)
        ):
            return min(
                (item for item in compensations if item.effective_from == first_effective_date),
                key=lambda item: item.effective_from,
            )
        if allow_before_first_version and first_effective_date and month_start(pay_period) < first_effective_date:
            return None
        raise ValueError(f"No effective compensation version exists for {pay_period}")
    return max(applicable, key=lambda item: item.effective_from)


def _slab_tax(taxable_income: Decimal, policy_rules: dict) -> Decimal:
    """Calculate tax before rebate, surcharge, and cess."""
    rules = policy_rules or {}
    slabs = rules.get("slabs")
    if not isinstance(slabs, list) or not slabs:
        raise ValueError("Approved tax policy requires one or more slabs")
    remaining = max(as_money(taxable_income), Decimal("0"))
    previous_limit = Decimal("0")
    tax = Decimal("0")
    for slab in slabs:
        if not isinstance(slab, dict):
            raise ValueError("Each tax slab must be an object")
        upper_limit = slab.get("up_to")
        rate = Decimal(str(slab.get("rate", 0)))
        if rate < 0 or rate > 1:
            raise ValueError("Tax slab rate must be between 0 and 1")
        if upper_limit is not None and as_money(upper_limit) <= previous_limit:
            raise ValueError("Tax slab limits must be in ascending order")
        taxable_band = remaining if upper_limit is None else min(remaining, as_money(upper_limit) - previous_limit)
        if taxable_band > 0:
            tax += taxable_band * rate
            remaining -= taxable_band
        if upper_limit is None:
            break
        previous_limit = as_money(upper_limit)
        if remaining <= 0:
            break
    if remaining > 0:
        raise ValueError("Approved tax policy must include an open-ended final slab")
    return tax.quantize(MONEY, rounding=ROUND_HALF_UP)


def _income_tax_after_rebate(taxable_income: Decimal, policy_rules: dict) -> tuple[Decimal, Decimal, Decimal]:
    """Return slab tax, rebate, and income tax before surcharge/cess."""
    rules = policy_rules or {}
    slab_tax = _slab_tax(taxable_income, rules)
    rebate_rules = rules.get("rebate") or {}
    rebate_amount = Decimal("0")
    if rebate_rules and taxable_income <= as_money(rebate_rules.get("income_limit")):
        rebate_amount = min(slab_tax, as_money(rebate_rules.get("maximum_amount")))
    income_tax = slab_tax - rebate_amount
    # The policy decides whether relief applies immediately above the rebate
    # limit. This prevents a tax cliff without encoding a country rule here.
    if rebate_rules.get("marginal_relief") and taxable_income > as_money(rebate_rules.get("income_limit")):
        income_tax = min(income_tax, taxable_income - as_money(rebate_rules.get("income_limit")))
    return (
        slab_tax,
        rebate_amount,
        max(Decimal("0"), income_tax).quantize(MONEY, rounding=ROUND_HALF_UP),
    )


def tax_breakdown(taxable_income: Decimal, policy_rules: dict) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal]:
    """Return slab tax, rebate, surcharge, cess, and final annual tax.

    All thresholds/rates come from the active year policy. This function is
    deliberately not named after either Indian regime so later policy years
    can select their own valid rules without a new calculation function.
    """
    rules = policy_rules or {}
    slab_tax, rebate_amount, income_tax = _income_tax_after_rebate(taxable_income, rules)
    surcharge = Decimal("0")
    selected_surcharge = None
    for slab in sorted(rules.get("surcharge_slabs") or [], key=lambda value: as_money(value.get("over"))):
        if taxable_income > as_money(slab.get("over")):
            selected_surcharge = slab
    if selected_surcharge:
        rate = Decimal(str(selected_surcharge.get("rate", 0)))
        if rate < 0 or rate > 1:
            raise ValueError("Surcharge rate must be between 0 and 1")
        surcharge = income_tax * rate
        if selected_surcharge.get("marginal_relief", False):
            threshold = as_money(selected_surcharge.get("over"))
            _, _, tax_at_threshold = _income_tax_after_rebate(threshold, rules)
            surcharge = min(surcharge, max(Decimal("0"), tax_at_threshold + (taxable_income - threshold) - income_tax))
    cess_rate = Decimal(str(rules.get("cess_rate", 0)))
    if cess_rate < 0 or cess_rate > 1:
        raise ValueError("Cess rate must be between 0 and 1")
    cess = (income_tax + surcharge) * cess_rate
    return tuple(value.quantize(MONEY, rounding=ROUND_HALF_UP) for value in (slab_tax, rebate_amount, surcharge, cess, income_tax + surcharge + cess))


def calculate_annual_tax_projection(*, tax_year: str, as_of_period: str, compensations, actual_earnings_by_period: dict[str, Decimal], tds_deducted_ytd, other_income, previous_employer_taxable_income, previous_employer_tds, approved_deduction_total, policy_rules: dict, employment_start_date: date | None = None, employment_end_date: date | None = None) -> TaxProjection:
    """Project the FY tax using past actuals and future effective salary.

    `actual_earnings_by_period` must contain only final, published payroll
    amounts. Future months are forecast from effective compensation versions.
    """
    periods = tax_year_months(tax_year)
    if as_of_period not in periods:
        raise ValueError("as_of_period must fall inside the selected tax year")
    if employment_end_date and employment_start_date and employment_end_date < employment_start_date:
        raise ValueError("employment_end_date cannot be before employment_start_date")
    unknown_actual_periods = set(actual_earnings_by_period) - set(periods)
    if unknown_actual_periods:
        raise ValueError("Actual earnings contain a period outside the selected tax year")
    future_actuals = [period for period in actual_earnings_by_period if period > as_of_period]
    if future_actuals:
        raise ValueError("Actual earnings cannot be recorded after as_of_period")
    monthly_earnings = {}
    actual_ytd = Decimal("0")
    future_projection = Decimal("0")
    for period in periods:
        if period in actual_earnings_by_period:
            amount = as_money(actual_earnings_by_period[period])
            actual_ytd += amount
        elif not is_employed_for_period(period, employment_start_date, employment_end_date):
            amount = Decimal("0")
        else:
            compensation = compensation_for_month(compensations, period, allow_before_first_version=True)
            # A new joiner has no Nucleus salary before their first approved
            # salary version. A missing version after that date is still a
            # data error and is rejected by compensation_for_month.
            amount = (
                (compensation_monthly_earnings(compensation) * earnings_proration_factor(
                    payable_days_for_period(
                        period,
                        employment_start_date=employment_start_date,
                        employment_end_date=employment_end_date,
                    )
                )).quantize(MONEY, rounding=ROUND_HALF_UP)
                if compensation else Decimal("0")
            )
            # The running month remains a forecast until its payslip is
            # published. This is deliberately included in the TDS split.
            future_projection += amount
        monthly_earnings[period] = amount
    projected_income = actual_ytd + future_projection + as_money(other_income) + as_money(previous_employer_taxable_income)
    taxable_income = max(Decimal("0"), projected_income - as_money(approved_deduction_total) - as_money(policy_rules.get("standard_deduction")))
    slab_tax, rebate_amount, surcharge_amount, cess_amount, annual_tax = tax_breakdown(taxable_income, policy_rules)
    deducted = as_money(tds_deducted_ytd) + as_money(previous_employer_tds)
    remaining_tds = max(Decimal("0"), annual_tax - deducted)
    # Tax still includes an estimated salary for earlier unpaid months, but
    # their TDS cannot be collected retroactively. Spread remaining TDS only
    # over this month and the future months that have an approved salary.
    remaining_count = sum(
        1
        for period in periods
        if period >= as_of_period
        and period not in actual_earnings_by_period
        and is_employed_for_period(period, employment_start_date, employment_end_date)
        and compensation_for_month(compensations, period, allow_before_first_version=True) is not None
    )
    recommendation = remaining_tds if remaining_count == 0 else (remaining_tds / remaining_count).quantize(MONEY, rounding=ROUND_HALF_UP)
    current_compensation = (
        compensation_for_month(compensations, as_of_period, allow_before_first_version=True)
        if is_employed_for_period(as_of_period, employment_start_date, employment_end_date)
        else None
    )
    current_monthly = (
        (compensation_monthly_earnings(current_compensation) * earnings_proration_factor(
            payable_days_for_period(
                as_of_period,
                employment_start_date=employment_start_date,
                employment_end_date=employment_end_date,
            )
        )).quantize(MONEY, rounding=ROUND_HALF_UP)
        if current_compensation else Decimal("0")
    )
    return TaxProjection(
        tax_year=tax_year,
        actual_earnings_ytd=actual_ytd,
        projected_earnings_remaining=future_projection,
        projected_annual_income=projected_income,
        taxable_income=taxable_income,
        projected_annual_tax=annual_tax,
        slab_tax=slab_tax,
        rebate_amount=rebate_amount,
        surcharge_amount=surcharge_amount,
        cess_amount=cess_amount,
        tds_deducted_ytd=deducted,
        remaining_tds=remaining_tds,
        remaining_payroll_months=remaining_count,
        recommended_monthly_tds=recommendation,
        current_annualised_salary=(current_monthly * 12).quantize(MONEY),
        monthly_earnings=monthly_earnings,
    )
