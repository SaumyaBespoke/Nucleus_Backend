"""Insert expiry notices and approval reminders into the leave outbox.

These functions do not commit, and they do not change balances, requests,
or ledger rows. The operator command opens one transaction per insert.

Expiry notices run only when the current policy's
``expiry_notice_lead_days`` is a non-empty array of positive integers.
No interval is preset. A lead day N matches a run date when that date
plus N days is 31 December. The leave year is the year of that 31
December. ``notice_date`` in the idempotency key is the run date.

The notice quantity is the amount year-end would expire for that type:
the available quantity when the type does not carry forward, otherwise
the available quantity above the carry cap. Reserved quantity is already
excluded from available. A type with ``expires_at_leave_year_end`` false,
a missing balance, a zero expiring quantity, or an employee whose
``deleted`` flag is not false produces no row.

Approval reminders run only when the current policy's
``approval_reminder_after_days`` is a positive integer (2 under the HR policy
effective 1 September 2026). The scheduler runs them daily at 11:00 in
APP_TIMEZONE and passes that moment as ``at`` and its local date as ``on``. A
request qualifies when it has been pending for at least that many days at
``at`` (``submitted_at + days <= at``); without ``at``, the end of ``on`` (UTC)
is used. Each daily run inserts at most one reminder per request: the
idempotency key is the request and the run date ``on``, so a rerun the same
day inserts nothing and the next day's run reminds again while the request is
still ``pending``. Approved, rejected and cancelled requests are excluded.
Planned/unplanned-leave notice periods play no part.

The recipient facts are the snapshotted manager, or each active HR Admin
when the route is ``hr``. A request routed to HR with no HR Admin is left
without a row, so a later run can still insert the one reminder after an
HR Admin exists. A deleted employee is skipped.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from utils.decimal_formatting import format_quantity

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance
import security
from models.leave_notification import nc_leave_outbox
from models.leave_policy import nc_leave_policy, nc_leave_type
from models.leave_request import nc_leave_request
from services.leave.quantities import FOUR_PLACES

_ZERO = Decimal("0.0000")


class NoticeError(Exception):
    """The notice or reminder command cannot read a usable policy."""


@dataclass(frozen=True)
class ExpiryNotice:
    """One expiry notice to insert. The quantity is recalculated on insert."""

    job_code: uuid.UUID
    type_code: str
    leave_year: int
    notice_date: date

    @property
    def subject_id(self) -> uuid.UUID:
        return self.job_code


@dataclass(frozen=True)
class ApprovalReminder:
    """One approval reminder to insert while its request stays pending."""

    leave_request_code: uuid.UUID
    run_date: date
    run_at: datetime | None = None

    @property
    def subject_id(self) -> uuid.UUID:
        return self.leave_request_code


def plan_expiry_notices(session: Session, on: date) -> tuple[ExpiryNotice, ...]:
    """Return the expiry notices due on ``on`` without inserting them."""

    on = _on(on)
    policy = _current_policy(session)
    leads = None if policy is None else _lead_days(policy.expiry_notice_lead_days)
    if not leads:
        return ()
    notices: list[ExpiryNotice] = []
    for leave_year in _matched_years(on, leads):
        year_policy = _year_policy(session, leave_year)
        if year_policy is None:
            continue
        notices.extend(_notices_for_year(session, year_policy, leave_year, on))
    return tuple(notices)


def insert_expiry_notice(session: Session, notice: ExpiryNotice) -> str:
    """Insert one expiry notice, or report that it was already posted.

    Returns ``posted``, ``replayed``, or ``skipped``. A skipped notice has
    nothing left to expire, or the employee is no longer active. The
    balance row is not updated.
    """

    if type(notice) is not ExpiryNotice:
        raise NoticeError("expiry notice is not valid")
    key = _expiry_key(notice.job_code, notice.type_code, notice.leave_year, notice.notice_date)
    if _outbox_by_key(session, key) is not None:
        return "replayed"
    employee = session.get(nc_EmployeeDetails, notice.job_code)
    if employee is None or employee.deleted is not False:
        return "skipped"
    year_policy = _year_policy(session, notice.leave_year)
    if year_policy is None:
        return "skipped"
    leave_type = _type(session, year_policy, notice.type_code)
    if leave_type is None:
        return "skipped"
    balance = _balance(session, notice.job_code, notice.type_code, notice.leave_year)
    if balance is None:
        return "skipped"
    expiring = _expiring(_decimal(balance.available_quantity, "available quantity"), leave_type)
    if expiring <= _ZERO:
        return "skipped"
    if type(employee.user_id) is not uuid.UUID:
        raise NoticeError("employee user_id is missing")
    return _insert_outbox(
        session,
        event_type="leave_expiry_upcoming",
        key=key,
        job_code=notice.job_code,
        leave_request_code=None,
        payload={
            "job_code": str(notice.job_code),
            "user_id": str(employee.user_id),
            "type_code": notice.type_code,
            "leave_year": notice.leave_year,
            "notice_date": notice.notice_date.isoformat(),
            "quantity": format_quantity(expiring),
        },
    )


def plan_approval_reminders(
    session: Session, on: date, *, at: datetime | None = None
) -> tuple[ApprovalReminder, ...]:
    """Return pending requests that have been pending at least the reminder threshold."""

    on = _on(on)
    cutoff = _cutoff(on, at)
    policy = _current_policy(session)
    interval = None if policy is None else _reminder_days(policy.approval_reminder_after_days)
    if interval is None:
        return ()
    requests = session.scalars(
        select(nc_leave_request)
        .join(
            nc_EmployeeDetails,
            nc_leave_request.job_code == nc_EmployeeDetails.job_code,
        )
        .where(
            nc_leave_request.status == "pending",
            nc_EmployeeDetails.deleted == False,  # noqa: E712
        )
        .order_by(nc_leave_request.leave_request_code)
    ).all()
    due: list[ApprovalReminder] = []
    for request in requests:
        if _reminder_due(request.submitted_at, interval, cutoff):
            due.append(
                ApprovalReminder(
                    leave_request_code=request.leave_request_code,
                    run_date=on,
                    run_at=cutoff,
                )
            )
    return tuple(due)


def insert_approval_reminder(session: Session, reminder: ApprovalReminder) -> str:
    """Insert one reminder for a request that is still pending.

    Returns ``posted``, ``replayed``, or ``skipped``. The request row is
    locked and is not updated. A route to HR with no active reviewer is
    skipped so a later run can post the same due date once a reviewer
    is active.
    """

    if type(reminder) is not ApprovalReminder:
        raise NoticeError("approval reminder is not valid")
    request = _lock_request(session, reminder.leave_request_code)
    if request is None or request.status != "pending":
        return "skipped"
    employee = session.get(nc_EmployeeDetails, request.job_code)
    if employee is None or employee.deleted is not False:
        return "skipped"
    policy = _current_policy(session)
    interval = None if policy is None else _reminder_days(policy.approval_reminder_after_days)
    if interval is None:
        return "skipped"
    if not _reminder_due(request.submitted_at, interval, _cutoff(reminder.run_date, reminder.run_at)):
        return "skipped"
    reviewers: tuple[uuid.UUID, ...] = ()
    if request.routed_to == "hr":
        reviewers = _active_reviewers(session)
        if not reviewers:
            return "skipped"
    elif request.routed_to != "manager" or type(request.assigned_approver_user_id) is not uuid.UUID:
        return "skipped"
    if type(employee.user_id) is not uuid.UUID:
        raise NoticeError("employee user_id is missing")
    key = _reminder_key(request.leave_request_code, reminder.run_date)
    quantity = _decimal(request.total_quantity, "total quantity")
    payload = {
        "leave_request_code": str(request.leave_request_code),
        "job_code": str(request.job_code),
        "user_id": str(employee.user_id),
        "type_code": request.type_code,
        "leave_year": request.leave_year,
        "start_date": request.start_date.isoformat(),
        "end_date": request.end_date.isoformat(),
        "total_quantity": format_quantity(quantity),
        "routed_to": request.routed_to,
        "assigned_approver_user_id": None
        if request.assigned_approver_user_id is None
        else str(request.assigned_approver_user_id),
    }
    if request.routed_to == "hr":
        payload["hr_admin_user_ids"] = [str(value) for value in reviewers]
    return _insert_outbox(
        session,
        event_type="leave_approval_reminder",
        key=key,
        job_code=request.job_code,
        leave_request_code=request.leave_request_code,
        payload=payload,
    )


def _notices_for_year(
    session: Session,
    year_policy: nc_leave_policy,
    leave_year: int,
    on: date,
) -> list[ExpiryNotice]:
    types = list(
        session.scalars(
            select(nc_leave_type)
            .where(
                nc_leave_type.leave_policy_id == year_policy.leave_policy_id,
                nc_leave_type.expires_at_leave_year_end.is_(True),
            )
            .order_by(nc_leave_type.type_code)
        ).all()
    )
    by_code = {leave_type.type_code: leave_type for leave_type in types}
    if not by_code:
        return []
    balances = session.scalars(
        select(nc_leave_balance)
        .join(
            nc_EmployeeDetails,
            nc_leave_balance.job_code == nc_EmployeeDetails.job_code,
        )
        .where(
            nc_leave_balance.leave_year == leave_year,
            nc_leave_balance.type_code.in_(tuple(by_code)),
            nc_EmployeeDetails.deleted == False,  # noqa: E712
        )
        .order_by(nc_leave_balance.job_code, nc_leave_balance.type_code)
    ).all()
    notices: list[ExpiryNotice] = []
    for balance in balances:
        leave_type = by_code[balance.type_code]
        expiring = _expiring(
            _decimal(balance.available_quantity, "available quantity"),
            leave_type,
        )
        if expiring <= _ZERO:
            continue
        notices.append(
            ExpiryNotice(
                job_code=balance.job_code,
                type_code=balance.type_code,
                leave_year=leave_year,
                notice_date=on,
            )
        )
    return notices


def _insert_outbox(
    session: Session,
    *,
    event_type: str,
    key: str,
    job_code: uuid.UUID,
    leave_request_code: uuid.UUID | None,
    payload: dict,
) -> str:
    if _outbox_by_key(session, key) is not None:
        return "replayed"
    row = nc_leave_outbox(
        event_type=event_type,
        idempotency_key=key,
        job_code=job_code,
        leave_request_code=leave_request_code,
        payload=payload,
        status="pending",
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        session.expunge(row)
        if _outbox_by_key(session, key) is None:
            raise
        return "replayed"
    return "posted"


def _expiring(available: Decimal, leave_type: nc_leave_type) -> Decimal:
    """Return the quantity year-end would expire, without posting it."""

    if leave_type.expires_at_leave_year_end is not True:
        return _ZERO
    if available < _ZERO:
        raise NoticeError("available quantity is negative")
    if leave_type.allow_carry_forward is not True:
        return available
    cap = leave_type.carry_forward_cap
    if type(cap) is not Decimal or not cap.is_finite() or cap < _ZERO:
        raise NoticeError("carry forward cap is missing")
    if cap != cap.quantize(FOUR_PLACES):
        raise NoticeError("carry forward cap must have four decimal places")
    excess = available - cap
    if excess <= _ZERO:
        return _ZERO
    return excess


def _current_policy(session: Session) -> nc_leave_policy | None:
    rows = list(
        session.scalars(
            select(nc_leave_policy).where(nc_leave_policy.effective_to.is_(None))
        ).all()
    )
    if len(rows) > 1:
        raise NoticeError("more than one current leave policy")
    if not rows:
        return None
    return rows[0]


def _year_policy(session: Session, leave_year: int) -> nc_leave_policy | None:
    rows = list(
        session.scalars(
            select(nc_leave_policy).where(
                nc_leave_policy.effective_from == date(leave_year, 1, 1)
            )
        ).all()
    )
    if len(rows) > 1:
        raise NoticeError("leave policy for 1 January of the leave year is ambiguous")
    if not rows:
        return None
    return rows[0]


def _type(session: Session, policy: nc_leave_policy, type_code: str) -> nc_leave_type | None:
    return session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policy.leave_policy_id,
            nc_leave_type.type_code == type_code,
            nc_leave_type.expires_at_leave_year_end.is_(True),
        )
    ).one_or_none()


def _balance(
    session: Session, job_code: uuid.UUID, type_code: str, leave_year: int
) -> nc_leave_balance | None:
    return session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == leave_year,
        )
    ).one_or_none()


def _active_reviewers(session: Session) -> tuple[uuid.UUID, ...]:
    return security.hr_admin_user_ids(session)


def _lock_request(session: Session, request_id: uuid.UUID) -> nc_leave_request | None:
    statement = (
        select(nc_leave_request)
        .where(nc_leave_request.leave_request_code == request_id)
        .execution_options(populate_existing=True)
    )
    if session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update()
    return session.scalars(statement).one_or_none()


def _outbox_by_key(session: Session, key: str) -> nc_leave_outbox | None:
    return session.scalars(
        select(nc_leave_outbox).where(nc_leave_outbox.idempotency_key == key)
    ).one_or_none()


def _lead_days(value: object) -> list[int] | None:
    if value is None:
        return None
    if type(value) is not list:
        raise NoticeError("expiry_notice_lead_days must be a list or null")
    if value == []:
        return None
    days: list[int] = []
    for item in value:
        if type(item) is bool or type(item) is not int or item <= 0:
            raise NoticeError("expiry_notice_lead_days must contain positive integers")
        if item in days:
            raise NoticeError("expiry_notice_lead_days must not contain duplicate days")
        days.append(item)
    return days


def _reminder_days(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is bool or type(value) is not int or value <= 0:
        raise NoticeError("approval_reminder_after_days must be a positive integer or null")
    return value


def _matched_years(on: date, leads: list[int]) -> tuple[int, ...]:
    years: list[int] = []
    for lead in leads:
        try:
            expiry = on + timedelta(days=lead)
        except OverflowError as exc:
            raise NoticeError("expiry notice date is out of range") from exc
        if expiry.month == 12 and expiry.day == 31 and expiry.year not in years:
            years.append(expiry.year)
    return tuple(years)


def _cutoff(on: date, at: datetime | None) -> datetime:
    """The run moment: ``at`` (timezone-aware) or the end of ``on`` in UTC."""
    if at is None:
        return datetime.combine(on, time.max, tzinfo=timezone.utc)
    if type(at) is not datetime or at.tzinfo is None:
        raise NoticeError("at must be a timezone-aware datetime")
    return at


def _reminder_due(submitted_at: object, interval: int, cutoff: datetime) -> bool:
    if type(submitted_at) is not datetime:
        raise NoticeError("submitted_at must be a datetime")
    moment = submitted_at if submitted_at.tzinfo else submitted_at.replace(tzinfo=timezone.utc)
    return moment + timedelta(days=interval) <= cutoff


def _on(value: object) -> date:
    if type(value) is not date:
        raise NoticeError("on must be a date")
    return value


def _decimal(value: object, name: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite():
        raise NoticeError(f"{name} is not a Decimal")
    if value != value.quantize(FOUR_PLACES):
        raise NoticeError(f"{name} must have four decimal places")
    return value


def _expiry_key(job_code: uuid.UUID, type_code: str, leave_year: int, notice_date: date) -> str:
    return (
        f"leave_expiry_upcoming:{job_code}:{type_code}:{leave_year}:"
        f"{notice_date.isoformat()}"
    )


def _reminder_key(leave_request_code: uuid.UUID, reminder_date: date) -> str:
    return f"leave_approval_reminder:{leave_request_code}:{reminder_date.isoformat()}"
