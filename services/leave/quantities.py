"""Decimal leave quantities.

The leave policy has one category, earned leave, with an annual entitlement
of 24 days. Monthly earned leave uses cumulative half-up rounding, so each
calendar month credits exactly 2.0000 and the twelve credits total 24.0000.
This module does not read or write balances.
"""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext

FOUR_PLACES = Decimal("0.0001")
MONTHS_IN_YEAR = 12
EL_ANNUAL_ENTITLEMENT = Decimal("24.0000")
EL_MONTHLY_ACCRUAL = Decimal("2.0000")
SUPPORTED_LEAVE_TYPES = frozenset({"EL"})
SESSION_QUANTITY = Decimal("0.5000")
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
