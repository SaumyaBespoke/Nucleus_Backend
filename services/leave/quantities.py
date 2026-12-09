"""Decimal leave quantities.

The leave policy has one category, earned leave, with an annual entitlement
of 24 days. Monthly earned leave uses cumulative half-up rounding, so each
calendar month credits exactly 2.0000 and the twelve credits total 24.0000.

From the HR policy effective 1 September 2026 (accrual periods from September 2026), a
joining or leaving month is credited pro rata: ``2 x days employed / days in the month``,
rounded half-up to four places like every other leave quantity, and the earned-leave
position may not be raised above ``EL_MAX_BALANCE`` (60) by accrual. Anything above 60 is
pending encashment. This module does not read or write balances.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext

FOUR_PLACES = Decimal("0.0001")
MONTHS_IN_YEAR = 12
EL_ANNUAL_ENTITLEMENT = Decimal("24.0000")
EL_MONTHLY_ACCRUAL = Decimal("2.0000")
SUPPORTED_LEAVE_TYPES = frozenset({"EL"})
SESSION_QUANTITY = Decimal("0.5000")
# HR policy effective 1 September 2026.
EL_POLICY_2026_09_EFFECTIVE = date(2026, 9, 1)
EL_MAX_BALANCE = Decimal("60.0000")
MIN_LEAVE_YEAR = 2000
MAX_LEAVE_YEAR = 9999


class LeaveQuantityError(ValueError):
    """A leave quantity or accrual argument is not valid."""


def round_half_up(value: Decimal) -> Decimal:
    """Round a finite Decimal half-up (half away from zero) to four places.

    Positive results follow PostgreSQL ``ROUND(numeric, 4)``. Binary floats
    are rejected so a leave quantity cannot be converted from ``float``.
    """
    if type(value) is not Decimal:
        raise LeaveQuantityError("quantity must be a Decimal")
    if not value.is_finite():
        raise LeaveQuantityError("quantity must be finite")
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_UP
        return value.quantize(FOUR_PLACES)


def earned_leave_cumulative(month: int) -> Decimal:
    """Return ``ROUND(24 * month / 12, 4)`` for month 0 through 12.

    Month 0 is defined as 0.0000. Month 12 is exactly 24.0000. Every month
    from 1 through 12 therefore credits exactly 2.0000.
    """
    month_number = _require_month(month, minimum=0)
    if month_number == 0:
        return Decimal("0.0000")
    return round_half_up(
        EL_ANNUAL_ENTITLEMENT * Decimal(month_number) / Decimal(MONTHS_IN_YEAR)
    )


def earned_leave_credit(month: int) -> Decimal:
    """Return the earned-leave credit posted for calendar month 1 through 12.

    ``credit(i) = cumulative(i) - cumulative(i - 1)``, with cumulative values
    rounded half-up to four decimal places before subtraction. With an
    annual entitlement of 24, that credit is 2.0000 in every month.
    """
    month_number = _require_month(month, minimum=1)
    return earned_leave_cumulative(month_number) - earned_leave_cumulative(month_number - 1)


def employed_days_in_month(
    month_end: date, joining_date: date | None, last_working_date: date | None
) -> int:
    """Calendar days of the month ending ``month_end`` on which the employee was employed.

    Both the joining date and the last working date count as employed days. A missing
    joining date, a join after the month or a last working date before it gives 0.
    """
    month_end = _require_date(month_end, "month_end")
    if joining_date is None:
        return 0
    joining_date = _require_date(joining_date, "joining_date")
    month_start = month_end.replace(day=1)
    first = max(month_start, joining_date)
    last = month_end
    if last_working_date is not None:
        last = min(month_end, _require_date(last_working_date, "last_working_date"))
    if last < first:
        return 0
    return (last - first).days + 1


def prorated_monthly_credit(employed_days: int, days_in_month: int) -> Decimal:
    """``ROUND(2 x employed_days / days_in_month, 4)``, half-up; a full month is exactly 2."""
    if type(employed_days) is not int or type(days_in_month) is not int:
        raise LeaveQuantityError("days must be integers")
    if not 28 <= days_in_month <= 31 or not 0 <= employed_days <= days_in_month:
        raise LeaveQuantityError("employed days must be within the month")
    if employed_days == days_in_month:
        return EL_MONTHLY_ACCRUAL
    with localcontext() as ctx:
        ctx.prec = 28
        return round_half_up(EL_MONTHLY_ACCRUAL * Decimal(employed_days) / Decimal(days_in_month))


def capped_credit(credit: Decimal, position: Decimal, maximum: Decimal = EL_MAX_BALANCE) -> Decimal:
    """The part of ``credit`` that keeps ``position`` at or below ``maximum`` (never negative)."""
    room = maximum - position
    if room <= Decimal("0"):
        return Decimal("0.0000")
    return credit if credit <= room else round_half_up(room)


def pending_encashment(position: Decimal, maximum: Decimal = EL_MAX_BALANCE) -> Decimal:
    """Earned leave above the maximum balance: ``max(0, position - maximum)``."""
    excess = position - maximum
    return round_half_up(excess) if excess > Decimal("0") else Decimal("0.0000")


def earned_leave_credits_for_joiner(joining_month: int) -> tuple[Decimal, ...]:
    """Return earned-leave credits from the joining month through December.

    The joining month counts in full and uses the same full-year schedule.
    Months before joining are omitted. Later months are not pulled forward
    into this result; each value is that month's own credit.
    """
    first_month = _require_month(joining_month, minimum=1)
    return tuple(earned_leave_credit(month) for month in range(first_month, MONTHS_IN_YEAR + 1))


def eligible_upfront_months(joining_date: date, leave_year: int) -> int:
    """Count months from the joining month through December.

    The joining month counts in full, whatever the day of that month.
    A joining date in an earlier year covers all twelve months of ``leave_year``.
    A joining date after ``leave_year`` covers none.
    """
    joined_on = _require_date(joining_date, "joining_date")
    year = _require_leave_year(leave_year)
    if joined_on.year > year:
        return 0
    if joined_on.year < year:
        return MONTHS_IN_YEAR
    return MONTHS_IN_YEAR - joined_on.month + 1


def prorate_upfront(
    annual_entitlement: Decimal,
    joining_date: date,
    leave_year: int,
) -> Decimal:
    """Prorate an annual quantity by eligible months.

    The result is ``ROUND(annual_entitlement * eligible_months / 12, 4)``.
    Earned leave does not use this function. Its monthly credit is
    ``earned_leave_credit``.
    """
    entitlement = _require_entitlement(annual_entitlement)
    months = eligible_upfront_months(joining_date, leave_year)
    if months == 0:
        return Decimal("0.0000")
    return round_half_up(entitlement * Decimal(months) / Decimal(MONTHS_IN_YEAR))


def _require_month(month: object, *, minimum: int) -> int:
    if type(month) is not int or month < minimum or month > MONTHS_IN_YEAR:
        span = "0 to 12" if minimum == 0 else "1 to 12"
        raise LeaveQuantityError(f"month must be an integer from {span}")
    return month


def _require_leave_year(leave_year: object) -> int:
    if type(leave_year) is not int:
        raise LeaveQuantityError("leave_year must be an integer")
    if leave_year < MIN_LEAVE_YEAR or leave_year > MAX_LEAVE_YEAR:
        raise LeaveQuantityError(
            f"leave_year must be from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    return leave_year


def _require_date(value: object, name: str) -> date:
    if type(value) is not date:
        raise LeaveQuantityError(f"{name} must be a datetime.date")
    return value


def _require_entitlement(annual_entitlement: object) -> Decimal:
    if type(annual_entitlement) is not Decimal:
        raise LeaveQuantityError("annual entitlement must be a Decimal")
    if not annual_entitlement.is_finite():
        raise LeaveQuantityError("annual entitlement must be finite")
    if annual_entitlement < 0:
        raise LeaveQuantityError("annual entitlement must not be negative")
    quantized = round_half_up(annual_entitlement)
    if annual_entitlement != quantized:
        raise LeaveQuantityError("annual entitlement must have at most four decimal places")
    return quantized
