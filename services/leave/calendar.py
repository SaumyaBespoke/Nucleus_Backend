"""Calendar sessions for a leave request.

Weekends and the holiday dates supplied by the caller are not leave.
A full day is two sessions of 0.5000. A half day is one of those sessions.
A request stays inside one leave year. The retroactive window is a count of
calendar days and does not read the clock. This module does not detect
overlapping requests or reserve a balance.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from services.leave.quantities import SESSION_QUANTITY

FULL_DAY = "full"
FIRST_HALF = "first_half"
SECOND_HALF = "second_half"
Portion = Literal["full", "first_half", "second_half"]
SessionName = Literal["first_half", "second_half"]
_PORTIONS = frozenset({FULL_DAY, FIRST_HALF, SECOND_HALF})
_SESSION_ORDER = (FIRST_HALF, SECOND_HALF)
DEFAULT_RETROACTIVE_WINDOW_DAYS = 7
_SATURDAY = 5
_SUNDAY = 6


class CalendarRuleError(ValueError):
    """A date range or retroactive argument breaks a leave calendar rule."""


@dataclass(frozen=True, slots=True)
class LeaveSession:
    """One half-day session that counts as leave."""

    leave_date: date
    session: SessionName
    quantity: Decimal = SESSION_QUANTITY

    def __post_init__(self) -> None:
        if type(self.leave_date) is not date:
            raise CalendarRuleError("leave_date must be a datetime.date")
        if self.session not in _SESSION_ORDER:
            raise CalendarRuleError("session must be first_half or second_half")
        if type(self.quantity) is not Decimal or self.quantity != SESSION_QUANTITY:
            raise CalendarRuleError("a session quantity must be 0.5000")


@dataclass(frozen=True, slots=True)
class RetroactiveWindow:
    """How a submission date sits against the earliest leave date.

    ``is_retroactive`` is true only when the earliest leave date is before
    the submission date. ``within_normal_window`` is true only when that
    request is retroactive and the gap is inside the inclusive window.
    ``hr_exception_required`` is true when the gap is longer than the window.
    A same-day or future leave date is not retroactive and is not inside the window.
    """

    is_retroactive: bool
    gap_days: int
    within_normal_window: bool
    hr_exception_required: bool


def expand_sessions(
    start_date: date,
    end_date: date,
    *,
    portion: Portion = FULL_DAY,
    holidays: Iterable[date] = (),
    saturday_is_weekend: bool = True,
    sunday_is_weekend: bool = True,
) -> tuple[LeaveSession, ...]:
    """Expand an inclusive date range into eligible half-day sessions.

    Saturday and Sunday are excluded when the matching flag is true. Both
    flags default to true. Dates in ``holidays`` are excluded as well.
    Sessions are ordered by date, with ``first_half`` before ``second_half``.
    A range that crosses 31 December, or that contains no working day, is rejected.
    """
    first = _require_date(start_date, "start_date")
    last = _require_date(end_date, "end_date")
    if last < first:
        raise CalendarRuleError("end_date must not be before start_date")
    if first.year != last.year:
        raise CalendarRuleError("a request cannot cross 31 December")
    selected = _require_portion(portion)
    closed_days = _require_holidays(holidays)
    if type(saturday_is_weekend) is not bool or type(sunday_is_weekend) is not bool:
        raise CalendarRuleError("weekend flags must be bool values")

    sessions: list[LeaveSession] = []
    day = first
    while True:
        if not _is_non_working(day, closed_days, saturday_is_weekend, sunday_is_weekend):
            for session_name in _sessions_for(selected):
                sessions.append(LeaveSession(leave_date=day, session=session_name))
        if day == last:
            break
        day = _next_day(day)
    if not sessions:
        raise CalendarRuleError("date range contains no working days")
    return tuple(sessions)


def total_quantity(sessions: Iterable[LeaveSession]) -> Decimal:
    """Sum session quantities. Each session contributes 0.5000."""
    total = Decimal("0.0000")
    for session in sessions:
        if type(session) is not LeaveSession:
            raise CalendarRuleError("sessions must be LeaveSession values")
        total += session.quantity
    return total


def assess_retroactive_window(
    submitted_date: date,
    earliest_leave_date: date,
    window_days: int = DEFAULT_RETROACTIVE_WINDOW_DAYS,
) -> RetroactiveWindow:
    """Compare calendar dates with an inclusive retroactive window.

    The default window is seven days. A retroactive gap of seven is inside it.
    A gap of eight or more requires an HR exception. A same-day or future
    request is not retroactive, so it is outside the normal window and does
    not require an HR exception.
    """
    submitted = _require_date(submitted_date, "submitted_date")
    earliest = _require_date(earliest_leave_date, "earliest_leave_date")
    window = _require_window_days(window_days)
    gap_days = (submitted - earliest).days
    is_retroactive = earliest < submitted
    within_normal_window = is_retroactive and gap_days <= window
    return RetroactiveWindow(
        is_retroactive=is_retroactive,
        gap_days=gap_days,
        within_normal_window=within_normal_window,
        hr_exception_required=is_retroactive and not within_normal_window,
    )


def _sessions_for(portion: Portion) -> tuple[SessionName, ...]:
    if portion == FULL_DAY:
        return _SESSION_ORDER
    if portion == FIRST_HALF:
        return (FIRST_HALF,)
    return (SECOND_HALF,)


def _is_non_working(
    day: date,
    holidays: set[date],
    saturday_is_weekend: bool,
    sunday_is_weekend: bool,
) -> bool:
    if day in holidays:
        return True
    if saturday_is_weekend and day.weekday() == _SATURDAY:
        return True
    if sunday_is_weekend and day.weekday() == _SUNDAY:
        return True
    return False


def _next_day(day: date) -> date:
    return date.fromordinal(day.toordinal() + 1)


def _require_date(value: object, name: str) -> date:
    if type(value) is not date:
        raise CalendarRuleError(f"{name} must be a datetime.date")
    return value


def _require_portion(portion: object) -> Portion:
    if type(portion) is not str or portion not in _PORTIONS:
        raise CalendarRuleError("portion must be full, first_half, or second_half")
    return portion


def _require_holidays(holidays: object) -> set[date]:
    if holidays is None or isinstance(holidays, (str, bytes)) or not isinstance(holidays, Iterable):
        raise CalendarRuleError("holidays must be a collection of dates")
    closed: set[date] = set()
    for holiday in holidays:
        if type(holiday) is not date:
            raise CalendarRuleError("each holiday must be a datetime.date")
        closed.add(holiday)
    return closed


def _require_window_days(window_days: object) -> int:
    if type(window_days) is not int or window_days < 0:
        raise CalendarRuleError("window_days must be a non-negative integer")
    return window_days
