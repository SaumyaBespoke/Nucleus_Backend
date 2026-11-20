"""Small, deterministic building blocks for the initial payroll calculation.

The first version uses amounts configured by Payroll Admin for the active salary
version. A future policy engine can replace PF/PT/TDS inputs without changing
the monthly calculation flow or the generated payslip format.
"""

from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


MONEY = Decimal("0.01")
PAYROLL_DAY_DIVISOR = Decimal("30")


def as_money(value: Decimal | int | str | None) -> Decimal:
    """Convert a database/input amount to a two-decimal monetary value."""
    return Decimal(str(value or 0)).quantize(MONEY, rounding=ROUND_HALF_UP)


def pay_period_dates(pay_period: str) -> tuple[date, date]:
    """Return the inclusive first/last calendar day for a validated YYYY-MM period."""
    year, month = (int(part) for part in pay_period.split("-", maxsplit=1))
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def payable_days_for_period(
    pay_period: str,
    *,
    employment_start_date: date | None = None,
    employment_end_date: date | None = None,
) -> Decimal:
    """Return paid calendar days for a fixed 30-day payroll month.

    A normal full month is always 30 paid days, including months with 28, 29,
    or 31 calendar days.  A joiner or leaver is paid only for the overlapping
    days, capped at the agreed 30-day divisor.  This is employment proration,
    not loss of pay.
    """
    period_start, period_end = pay_period_dates(pay_period)
    payable_start = max(period_start, employment_start_date) if employment_start_date else period_start
    payable_end = min(period_end, employment_end_date) if employment_end_date else period_end
    if payable_end < payable_start:
        return Decimal("0")
    calendar_days = Decimal((payable_end - payable_start).days + 1)
    return min(calendar_days, PAYROLL_DAY_DIVISOR)


def earnings_proration_factor(payable_days: Decimal) -> Decimal:
    """Return the 30-day fraction used only for monthly earnings."""
    if payable_days < 0 or payable_days > PAYROLL_DAY_DIVISOR:
        raise ValueError("Payable days must be between 0 and 30")
    return payable_days / PAYROLL_DAY_DIVISOR


def calculate_basic_salary(
    *,
    basic_salary: Decimal | int | str | None,
    hra: Decimal | int | str | None,
    special_allowance: Decimal | int | str | None,
    regular_bonus: Decimal | int | str | None,
    pf_applicable: bool | None,
    pf: Decimal | int | str | None,
    professional_tax: Decimal | int | str | None,
    tds: Decimal | int | str | None,
    tds_source: str = "compensation",
    earnings_proration: Decimal = Decimal("1"),
) -> tuple[list[dict], list[dict], Decimal, Decimal, Decimal]:
    """Calculate one employee's saved, effective salary structure."""

    if earnings_proration < 0 or earnings_proration > 1:
        raise ValueError("Earnings proration must be between 0 and 1")

    def prorated(value):
        return as_money(as_money(value) * earnings_proration)

    recurring = [
        ("basic", "Basic", prorated(basic_salary)),
        ("hra", "HRA", prorated(hra)),
        ("special_allowance", "Special Allowance", prorated(special_allowance)),
        ("regular_bonus", "Bonus", prorated(regular_bonus)),
    ]
    earnings = [
        {"line_key": key, "label": label, "amount": amount, "source": "compensation"}
        for key, label, amount in recurring
    ]
    deductions: list[dict] = []
    if pf_applicable and as_money(pf) > 0:
        deductions.append(
            {"line_key": "pf", "label": "PF (Employee)", "amount": as_money(pf), "source": "compensation"}
        )
    if as_money(professional_tax) > 0:
        deductions.append(
            {"line_key": "professional_tax", "label": "Professional Tax", "amount": as_money(professional_tax), "source": "compensation"}
        )
    if as_money(tds) > 0:
        deductions.append(
            {"line_key": "tds", "label": "TDS", "amount": as_money(tds), "source": tds_source}
        )

    gross_earnings = sum((row["amount"] for row in earnings), Decimal("0")).quantize(MONEY)
    total_deductions = sum((row["amount"] for row in deductions), Decimal("0")).quantize(MONEY)
    return earnings, deductions, gross_earnings, total_deductions, (gross_earnings - total_deductions).quantize(MONEY)
