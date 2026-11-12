"""Working-day expansion and the inclusive retroactive window."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from services.leave.calendar import (
    FIRST_HALF,
    FULL_DAY,
    SECOND_HALF,
    CalendarRuleError,
    assess_retroactive_window,
    expand_sessions,
    total_quantity,
)
from services.leave.quantities import SESSION_QUANTITY

FRIDAY = date(2026, 11, 20)
SATURDAY = date(2026, 11, 21)
SUNDAY = date(2026, 11, 22)
HOLIDAY = date(2026, 11, 23)
TUESDAY = date(2026, 11, 24)


def test_one_working_day_expands_to_two_half_day_sessions():
    wednesday = date(2026, 11, 18)
    sessions = expand_sessions(wednesday, wednesday)

    assert [session.session for session in sessions] == [FIRST_HALF, SECOND_HALF]
    assert [session.leave_date for session in sessions] == [wednesday, wednesday]
    assert all(session.quantity == SESSION_QUANTITY for session in sessions)
    assert all(type(session.quantity) is Decimal for session in sessions)
    assert total_quantity(sessions) == Decimal("1.0000")


def test_saturday_and_sunday_are_excluded():
    monday = date(2026, 11, 16)
    sessions = expand_sessions(monday, SUNDAY)

    assert SATURDAY not in {session.leave_date for session in sessions}
    assert SUNDAY not in {session.leave_date for session in sessions}
    assert total_quantity(sessions) == Decimal("5.0000")
    with pytest.raises(CalendarRuleError, match="no working days"):
        expand_sessions(SATURDAY, SUNDAY)


def test_a_company_holiday_is_excluded():
    tuesday = date(2026, 11, 17)
    thursday = date(2026, 11, 19)
    sessions = expand_sessions(tuesday, thursday, holidays={date(2026, 11, 18)})

    assert [session.leave_date for session in sessions] == [
        tuesday,
        tuesday,
        thursday,
        thursday,
    ]
    assert total_quantity(sessions) == Decimal("2.0000")
    with pytest.raises(CalendarRuleError, match="no working days"):
        expand_sessions(date(2026, 11, 18), date(2026, 11, 18), holidays=[date(2026, 11, 18)])


def test_weekend_and_holiday_together_count_two_days_for_20_through_24_november():
    assert FRIDAY.strftime("%A") == "Friday"
    assert HOLIDAY.strftime("%A") == "Monday"
    assert TUESDAY.strftime("%A") == "Tuesday"

    sessions = expand_sessions(FRIDAY, TUESDAY, holidays={HOLIDAY})

    assert [session.leave_date for session in sessions] == [
        FRIDAY,
        FRIDAY,
        TUESDAY,
        TUESDAY,
    ]
    assert [session.session for session in sessions] == [
        FIRST_HALF,
        SECOND_HALF,
        FIRST_HALF,
        SECOND_HALF,
    ]
    assert SATURDAY not in {session.leave_date for session in sessions}
    assert SUNDAY not in {session.leave_date for session in sessions}
    assert HOLIDAY not in {session.leave_date for session in sessions}
    assert total_quantity(sessions) == Decimal("2.0000")


def test_full_day_and_each_half_are_distinct_sessions():
    first = expand_sessions(FRIDAY, FRIDAY, portion=FIRST_HALF)
    second = expand_sessions(FRIDAY, FRIDAY, portion=SECOND_HALF)
    full = expand_sessions(FRIDAY, FRIDAY, portion=FULL_DAY)

    assert [(session.session, session.quantity) for session in first] == [
        (FIRST_HALF, Decimal("0.5000"))
    ]
    assert [(session.session, session.quantity) for session in second] == [
        (SECOND_HALF, Decimal("0.5000"))
    ]
    assert [session.session for session in full] == [FIRST_HALF, SECOND_HALF]
    assert total_quantity(full) == Decimal("1.0000")


def test_multi_day_half_day_range_keeps_one_session_per_working_day():
    thursday = date(2026, 11, 19)
    sessions = expand_sessions(thursday, FRIDAY, portion=FIRST_HALF)

    assert [(session.leave_date, session.session) for session in sessions] == [
        (thursday, FIRST_HALF),
        (FRIDAY, FIRST_HALF),
    ]
    assert total_quantity(sessions) == Decimal("1.0000")


def test_a_weekend_flag_can_keep_that_day_as_a_working_day():
    sessions = expand_sessions(SATURDAY, SATURDAY, saturday_is_weekend=False)

    assert [session.leave_date for session in sessions] == [SATURDAY, SATURDAY]
    assert total_quantity(sessions) == Decimal("1.0000")


def test_the_final_supported_date_does_not_build_the_next_day():
    last_day = date.max
    day_before = date(9999, 12, 30)
    sessions = expand_sessions(
        day_before,
        last_day,
        saturday_is_weekend=False,
        sunday_is_weekend=False,
    )

    assert last_day == date(9999, 12, 31)
    assert [session.leave_date for session in sessions] == [
        day_before,
        day_before,
        last_day,
        last_day,
    ]
    assert total_quantity(sessions) == Decimal("2.0000")


def test_a_range_that_crosses_31_december_is_rejected():
    with pytest.raises(CalendarRuleError, match="31 December"):
        expand_sessions(date(2026, 12, 31), date(2027, 1, 1))


def test_seven_calendar_days_are_inside_the_retroactive_window():
    submitted = date(2026, 11, 27)
    earliest = date(2026, 11, 20)
    result = assess_retroactive_window(submitted, earliest)

    assert (submitted - earliest).days == 7
    assert result.gap_days == 7
    assert result.is_retroactive is True
    assert result.within_normal_window is True
    assert result.hr_exception_required is False


def test_eight_calendar_days_require_an_hr_exception():
    submitted = date(2026, 11, 28)
    earliest = date(2026, 11, 20)
    result = assess_retroactive_window(submitted, earliest)

    assert (submitted - earliest).days == 8
    assert result.gap_days == 8
    assert result.is_retroactive is True
    assert result.within_normal_window is False
    assert result.hr_exception_required is True


def test_a_future_dated_request_is_not_retroactive():
    result = assess_retroactive_window(date(2026, 11, 12), date(2026, 11, 20))

    assert result.gap_days == -8
    assert result.is_retroactive is False
    assert result.within_normal_window is False
    assert result.hr_exception_required is False


def test_the_submission_date_itself_is_not_retroactive():
    result = assess_retroactive_window(FRIDAY, FRIDAY)

    assert result.gap_days == 0
    assert result.is_retroactive is False
    assert result.hr_exception_required is False


@pytest.mark.parametrize(
    ("start", "end", "kwargs"),
    [
        (date(2026, 11, 20), date(2026, 11, 19), {}),
        (datetime(2026, 11, 20, 8, 0), date(2026, 11, 20), {}),
        (date(2026, 11, 20), date(2026, 11, 20), {"portion": "morning"}),
        (date(2026, 11, 20), date(2026, 11, 20), {"holidays": [datetime(2026, 11, 23)]}),
        (date(2026, 11, 20), date(2026, 11, 20), {"saturday_is_weekend": 1}),
    ],
)
def test_calendar_expansion_rejects_invalid_arguments(start, end, kwargs):
    with pytest.raises(CalendarRuleError):
        expand_sessions(start, end, **kwargs)


@pytest.mark.parametrize("portion", [None, [], {}])
def test_unhashable_portion_raises_a_calendar_error(portion):
    with pytest.raises(CalendarRuleError, match="portion"):
        expand_sessions(FRIDAY, FRIDAY, portion=portion)


def test_retroactive_window_rejects_an_invalid_window():
    with pytest.raises(CalendarRuleError):
        assess_retroactive_window(FRIDAY, FRIDAY, window_days=-1)
    with pytest.raises(CalendarRuleError):
        assess_retroactive_window(FRIDAY, FRIDAY, window_days=True)
