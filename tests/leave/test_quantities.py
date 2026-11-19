"""Earned-leave rounding. Monthly credit is 2 days and the year is 24."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from services.leave.quantities import (
    EL_ANNUAL_ENTITLEMENT,
    EL_MONTHLY_ACCRUAL,
    LeaveQuantityError,
    earned_leave_credit,
    earned_leave_credits_for_joiner,
    earned_leave_cumulative,
    eligible_upfront_months,
    prorate_upfront,
    round_half_up,
)

EXPECTED_CREDITS = (EL_MONTHLY_ACCRUAL,) * 12

EXPECTED_CUMULATIVE = tuple(
    EL_MONTHLY_ACCRUAL * month for month in range(1, 13)
)


def test_monthly_earned_leave_credits_match_the_cumulative_schedule():
    credits = tuple(earned_leave_credit(month) for month in range(1, 13))

    assert credits == EXPECTED_CREDITS
    assert all(type(credit) is Decimal for credit in credits)


def test_cumulative_earned_leave_matches_each_month():
    assert earned_leave_cumulative(0) == Decimal("0.0000")
    cumulative = tuple(earned_leave_cumulative(month) for month in range(1, 13))
    assert cumulative == EXPECTED_CUMULATIVE


def test_every_month_credits_two_days():
    credits = [earned_leave_credit(month) for month in range(1, 13)]

    assert credits == [EL_MONTHLY_ACCRUAL] * 12
    assert credits[0] == credits[1] == credits[11] == Decimal("2.0000")


def test_twelve_earned_leave_credits_total_exactly_twenty_four():
    total = sum(
        (earned_leave_credit(month) for month in range(1, 13)),
        Decimal("0.0000"),
    )

    assert total == Decimal("24.0000")
    assert total == EL_ANNUAL_ENTITLEMENT
    assert earned_leave_cumulative(12) == Decimal("24.0000")


def test_twenty_four_divided_by_twelve_is_the_monthly_credit():
    independent_month = round_half_up(Decimal(24) / Decimal(12))
    independent_total = independent_month * 12

    assert independent_month == EL_MONTHLY_ACCRUAL
    assert independent_total == EL_ANNUAL_ENTITLEMENT
    assert independent_total == sum(
        (earned_leave_credit(month) for month in range(1, 13)),
        Decimal("0.0000"),
    )


def test_march_joiner_uses_the_full_year_schedule_from_march():
    credits = earned_leave_credits_for_joiner(3)

    assert len(credits) == 10
    assert credits[0] == Decimal("2.0000")
    assert credits[0] == earned_leave_cumulative(3) - earned_leave_cumulative(2)
    assert sum(credits, Decimal("0.0000")) == Decimal("20.0000")


@pytest.mark.parametrize("month", [0, 13, -1, True, 1.5, "6", None])
def test_earned_leave_credit_rejects_an_invalid_month(month):
    with pytest.raises(LeaveQuantityError):
        earned_leave_credit(month)


_SAMPLE = Decimal("7.0000")


@pytest.mark.parametrize("entitlement", [_SAMPLE])
def test_january_joiner_receives_the_full_upfront_entitlement(entitlement):
    assert entitlement == Decimal("7.0000")
    assert prorate_upfront(entitlement, date(2026, 1, 1), 2026) == Decimal("7.0000")
    assert prorate_upfront(entitlement, date(2026, 1, 31), 2026) == Decimal("7.0000")


@pytest.mark.parametrize("entitlement", [_SAMPLE, _SAMPLE])
def test_july_joiner_receives_three_and_a_half_days(entitlement):
    assert eligible_upfront_months(date(2026, 7, 1), 2026) == 6
    assert eligible_upfront_months(date(2026, 7, 31), 2026) == 6
    assert prorate_upfront(entitlement, date(2026, 7, 15), 2026) == Decimal("3.5000")


@pytest.mark.parametrize("entitlement", [_SAMPLE, _SAMPLE])
def test_december_joiner_receives_one_rounded_month(entitlement):
    assert eligible_upfront_months(date(2026, 12, 1), 2026) == 1
    assert eligible_upfront_months(date(2026, 12, 31), 2026) == 1
    assert prorate_upfront(entitlement, date(2026, 12, 31), 2026) == Decimal("0.5833")


def test_joining_month_counts_in_full_for_a_late_day():
    early = prorate_upfront(_SAMPLE, date(2026, 7, 1), 2026)
    late = prorate_upfront(_SAMPLE, date(2026, 7, 31), 2026)

    assert early == late == Decimal("3.5000")


def test_joiner_from_an_earlier_year_receives_the_full_entitlement():
    assert eligible_upfront_months(date(2025, 11, 30), 2026) == 12
    assert prorate_upfront(_SAMPLE, date(2025, 11, 30), 2026) == Decimal("7.0000")


def test_joiner_after_the_leave_year_receives_nothing():
    assert eligible_upfront_months(date(2027, 1, 1), 2026) == 0
    assert prorate_upfront(_SAMPLE, date(2027, 1, 1), 2026) == Decimal("0.0000")


@pytest.mark.parametrize(
    ("entitlement", "joining_date", "leave_year"),
    [
        (Decimal("-1.0000"), date(2026, 1, 1), 2026),
        (7, date(2026, 1, 1), 2026),
        (7.0, date(2026, 1, 1), 2026),
        (Decimal("7.00001"), date(2026, 1, 1), 2026),
        (_SAMPLE, datetime(2026, 1, 1, 9, 0), 2026),
        (_SAMPLE, "2026-01-01", 2026),
        (_SAMPLE, None, 2026),
        (_SAMPLE, date(2026, 1, 1), 1999),
        (_SAMPLE, date(2026, 1, 1), True),
        (_SAMPLE, date(2026, 1, 1), 2026.0),
    ],
)
def test_upfront_proration_rejects_invalid_inputs(entitlement, joining_date, leave_year):
    with pytest.raises(LeaveQuantityError):
        prorate_upfront(entitlement, joining_date, leave_year)
