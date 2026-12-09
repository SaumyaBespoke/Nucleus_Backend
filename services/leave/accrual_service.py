"""Month-end earned-leave accrual.

Casual leave and sick leave are not credited. ``allocate_upfront`` refuses
every type so a caller cannot post them.

Quantities come from ``services.leave.quantities``. Buckets and ledger rows
are written through the Phase 3 ledger. A month is credited once for an
employee; a second call with the same period replays that credit.

``date_of_joining`` and ``last_working_date`` are not mapped on
``nc_EmployeeDetails`` yet. They are read by those names from the employee
instance. A missing attribute is a null date. No other employee field is
used as a substitute. A null joining date skips the employee.

The caller owns the transaction. This module does not commit or roll back.
"""

import calendar
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from utils.decimal_formatting import format_quantity

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_notification import nc_leave_outbox
from models.leave_policy import nc_leave_policy, nc_leave_type
from services.leave.ledger import ZERO, LedgerPost, post_transaction
from models.leave_encashment import nc_leave_accrual_assessment
from services.leave.el_position import el_position
from services.leave.quantities import (
    EL_ANNUAL_ENTITLEMENT,
    EL_MAX_BALANCE,
    EL_POLICY_2026_09_EFFECTIVE,
    MAX_LEAVE_YEAR,
    MIN_LEAVE_YEAR,
    capped_credit,
    earned_leave_credit,
    employed_days_in_month,
    prorated_monthly_credit,
)

_ENTRY_FOR_SOURCE = {
    "upfront": "upfront_credit",
    "monthly_accrual": "monthly_accrual",
}


class AccrualError(ValueError):
    """The accrual operation was refused."""

    status_code = 422


class AccrualReferenceError(AccrualError):
    """The employee does not exist."""

    status_code = 404


class AccrualConflict(AccrualError):
    """An accrual key already belongs to a different credit."""

    status_code = 409


@dataclass(frozen=True)
class AccrualOutcome:
    """One employee and leave type considered for a credit."""

    job_code: uuid.UUID
    type_code: str
    leave_year: int
    accrual_period: date
    quantity: Decimal
    status: str
    reason: str | None = None
    leave_balance_bucket_id: uuid.UUID | None = None


def allocate_upfront(
    session: Session,
    job_code: uuid.UUID,
    leave_year: int,
    type_code: str,
) -> AccrualOutcome:
    """Refuse an upfront credit.

    The current policy has no upfront leave category. Employee and year are
    still validated so a bad argument is reported before the policy refusal.
    Nothing is written.
    """

    _employee(session, job_code)
    _leave_year(leave_year)
    if type(type_code) is not str:
        raise AccrualError("leave type must be EL")
    raise AccrualError("casual and sick leave are not available")


def accrue_month(
    session: Session,
    job_code: uuid.UUID,
    accrual_period: date,
    *,
    as_of: date,
) -> AccrualOutcome:
    """Post the earned-leave credit for one month that has ended.

    ``accrual_period`` is that month's last day.

    Periods before September 2026 keep the original rule: the credit is
    ``earned_leave_credit`` for that calendar month; a null joining date, a join after
    month-end, or a last working date before month-end posts nothing.

    From September 2026 (HR policy effective 1 September 2026) the joining and leaving
    months are pro rata and the credit never raises the EL position above 60; see
    ``_accrue_under_current_policy``.
    """

    employee = _employee(session, job_code)
    period = _month_end(accrual_period)
    today = _calendar_date(as_of, "as_of")
    year = _leave_year(period.year)
    if period > today:
        return _skipped(employee, "EL", year, period, "month has not ended")
    joining, last_working = _employment_dates(employee)
    if joining is None:
        return _skipped(employee, "EL", year, period, "date_of_joining is null")
    _require_employment_order(joining, last_working)
    if joining > period:
        return _skipped(employee, "EL", year, period, "joined after the accrual period")
    if period >= EL_POLICY_2026_09_EFFECTIVE:
        leave_type = _leave_type(
            session, year, "EL", credit_method="monthly", credit_timing="month_end"
        )
        if _entitlement(leave_type) != EL_ANNUAL_ENTITLEMENT:
            raise AccrualError("earned leave entitlement must be 24.0000")
        return _accrue_under_current_policy(
            session, employee, leave_type, year, period, joining, last_working
        )
    if last_working is not None and last_working < period:
        return _skipped(employee, "EL", year, period, "left before month-end")
    leave_type = _leave_type(
        session,
        year,
        "EL",
        credit_method="monthly",
        credit_timing="month_end",
    )
    if _entitlement(leave_type) != EL_ANNUAL_ENTITLEMENT:
        raise AccrualError("earned leave entitlement must be 24.0000")
    return _post_credit(
        session,
        employee=employee,
        leave_type=leave_type,
        leave_year=year,
        accrual_period=period,
        credit_date=period,
        quantity=earned_leave_credit(period.month),
        source="monthly_accrual",
    )


def _accrue_under_current_policy(
    session: Session,
    employee: nc_EmployeeDetails,
    leave_type: nc_leave_type,
    year: int,
    period: date,
    joining: date,
    last_working: date | None,
) -> AccrualOutcome:
    """Pro-rata first/last month, 60-day maximum, one recorded decision per month.

    The employee's EL balances are locked first, so leave use and encashment cannot change
    the position while it is read. A month already assessed is replayed exactly as decided,
    including a month assessed at the maximum: credits resume only for later months.
    """
    position = el_position(session, employee.job_code, lock=True)
    decided = _assessment(session, employee.job_code, period)
    if decided is not None:
        return _replay_assessment(employee, year, period, decided)
    employed = employed_days_in_month(period, joining, last_working)
    if employed == 0:
        return _skipped(employee, "EL", year, period, "not employed during the accrual period")
    prorated = prorated_monthly_credit(employed, period.day)
    credit = capped_credit(prorated, position.position)
    assessment = nc_leave_accrual_assessment(
        job_code=employee.job_code,
        type_code="EL",
        leave_year=year,
        accrual_period=period,
        employed_days=employed,
        days_in_month=period.day,
        prorated_quantity=prorated,
        position_before=position.position,
        maximum_balance=EL_MAX_BALANCE,
        credited_quantity=credit,
        status="credited" if credit > ZERO else "at_maximum",
    )
    if credit > ZERO:
        outcome = _post_credit(
            session,
            employee=employee,
            leave_type=leave_type,
            leave_year=year,
            accrual_period=period,
            credit_date=period,
            quantity=credit,
            source="monthly_accrual",
        )
        assessment.leave_balance_bucket_id = outcome.leave_balance_bucket_id
    else:
        outcome = _skipped(employee, "EL", year, period, "earned leave is at the 60-day maximum")
    try:
        with session.begin_nested():
            session.add(assessment)
            session.flush()
    except IntegrityError:
        _discard(session, assessment)
        decided = _assessment(session, employee.job_code, period)
        if decided is None:
            raise
        return _replay_assessment(employee, year, period, decided)
    return outcome


def _assessment(
    session: Session, job_code: uuid.UUID, period: date
) -> nc_leave_accrual_assessment | None:
    return session.scalars(
        select(nc_leave_accrual_assessment).where(
            nc_leave_accrual_assessment.job_code == job_code,
            nc_leave_accrual_assessment.type_code == "EL",
            nc_leave_accrual_assessment.accrual_period == period,
        )
    ).one_or_none()


def _replay_assessment(
    employee: nc_EmployeeDetails, year: int, period: date, decided: nc_leave_accrual_assessment
) -> AccrualOutcome:
    if decided.status == "at_maximum":
        return _skipped(employee, "EL", year, period, "earned leave is at the 60-day maximum")
    return AccrualOutcome(
        job_code=employee.job_code,
        type_code="EL",
        leave_year=year,
        accrual_period=period,
        quantity=_quantity(decided.credited_quantity),
        status="replayed",
        leave_balance_bucket_id=decided.leave_balance_bucket_id,
    )


def _post_credit(
    session: Session,
    *,
    employee: nc_EmployeeDetails,
    leave_type: nc_leave_type,
    leave_year: int,
    accrual_period: date,
    credit_date: date,
    quantity: Decimal,
    source: str,
) -> AccrualOutcome:
    key = _credit_key(employee.job_code, leave_type.type_code, accrual_period, source)
    existing = _bucket_by_key(session, key)
    if existing is None:
        balance = _snapshot(session, employee, leave_type, leave_year)
        existing, created = _insert_bucket(
            session,
            balance=balance,
            leave_type=leave_type,
            credit_date=credit_date,
            accrual_period=accrual_period,
            quantity=quantity,
            source=source,
            idempotency_key=key,
        )
    else:
        if _quantity(existing.original_quantity) != quantity:
            raise AccrualConflict("accrual key is already used by a different credit")
        created = False
    post_transaction(
        session,
        LedgerPost(
            entry_type=_ENTRY_FOR_SOURCE[source],
            idempotency_key=key,
            leave_balance_bucket_id=existing.leave_balance_bucket_id,
            actor_kind="system",
            credited_delta=quantity,
        ),
    )
    _outbox(
        session,
        employee=employee,
        type_code=leave_type.type_code,
        leave_year=leave_year,
        accrual_period=accrual_period,
        quantity=quantity,
    )
    return AccrualOutcome(
        job_code=employee.job_code,
        type_code=leave_type.type_code,
        leave_year=leave_year,
        accrual_period=accrual_period,
        quantity=quantity,
        status="posted" if created else "replayed",
        leave_balance_bucket_id=existing.leave_balance_bucket_id,
    )


def _snapshot(
    session: Session,
    employee: nc_EmployeeDetails,
    leave_type: nc_leave_type,
    leave_year: int,
) -> nc_leave_balance:
    found = _find_snapshot(session, employee.job_code, leave_type.type_code, leave_year)
    if found is not None:
        return found
    row = nc_leave_balance(
        job_code=employee.job_code,
        leave_type_id=leave_type.leave_type_id,
        type_code=leave_type.type_code,
        leave_year=leave_year,
        credited_quantity=ZERO,
        reserved_quantity=ZERO,
        used_quantity=ZERO,
        expired_quantity=ZERO,
        transferred_quantity=ZERO,
        written_off_quantity=ZERO,
        carried_in_quantity=ZERO,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        _discard(session, row)
        found = _find_snapshot(
            session, employee.job_code, leave_type.type_code, leave_year
        )
        if found is None:
            raise
        return found
    return row


def _insert_bucket(
    session: Session,
    *,
    balance: nc_leave_balance,
    leave_type: nc_leave_type,
    credit_date: date,
    accrual_period: date,
    quantity: Decimal,
    source: str,
    idempotency_key: str,
) -> tuple[nc_leave_balance_bucket, bool]:
    """Insert the bucket, or return the row that won the unique key.

    The boolean is true only when this call inserts the row. A uniqueness
    conflict means a concurrent invocation already created it.
    """
    row = nc_leave_balance_bucket(
        leave_balance_id=balance.leave_balance_id,
        job_code=balance.job_code,
        leave_type_id=leave_type.leave_type_id,
        type_code=leave_type.type_code,
        leave_year=balance.leave_year,
        source=source,
        credit_date=credit_date,
        accrual_period=accrual_period,
        original_quantity=quantity,
        reserved_quantity=ZERO,
        used_quantity=ZERO,
        expired_quantity=ZERO,
        transferred_quantity=ZERO,
        written_off_quantity=ZERO,
        idempotency_key=idempotency_key,
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError as exc:
        if row in session:
            session.expunge(row)
        found = _bucket_by_key(session, idempotency_key)
        if found is None:
            raise AccrualConflict("accrual period is already credited") from exc
        if _quantity(found.original_quantity) != quantity:
            raise AccrualConflict(
                "accrual key is already used by a different credit"
            ) from exc
        return found, False
    return row, True


def _outbox(
    session: Session,
    *,
    employee: nc_EmployeeDetails,
    type_code: str,
    leave_year: int,
    accrual_period: date,
    quantity: Decimal,
) -> None:
    key = (
        f"leave_accrued:{employee.job_code}:{type_code}:{accrual_period.isoformat()}"
    )
    if _outbox_by_key(session, key) is not None:
        return
    row = nc_leave_outbox(
        event_type="leave_accrued",
        idempotency_key=key,
        job_code=employee.job_code,
        payload={
            "job_code": str(employee.job_code),
            "user_id": str(employee.user_id),
            "type_code": type_code,
            "leave_year": leave_year,
            "accrual_period": accrual_period.isoformat(),
            "quantity": format_quantity(quantity),
        },
        status="pending",
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        _discard(session, row)
        if _outbox_by_key(session, key) is None:
            raise


def _discard(session: Session, row: object) -> None:
    """Drop an insert that the savepoint already removed, or that lost a race."""

    if row in session:
        session.expunge(row)


def _employee(session: Session, job_code: uuid.UUID) -> nc_EmployeeDetails:
    if type(job_code) is not uuid.UUID:
        raise AccrualError("job_code must be a UUID")
    employee = session.get(nc_EmployeeDetails, job_code)
    if employee is None:
        raise AccrualReferenceError("employee does not exist")
    if employee.deleted is not False:
        raise AccrualError("employee is not active")
    return employee


def _employment_dates(
    employee: nc_EmployeeDetails,
) -> tuple[date | None, date | None]:
    """Return joining and last-working dates without substituting another field."""

    return (
        _optional_date(getattr(employee, "date_of_joining", None), "date_of_joining"),
        _optional_date(
            getattr(employee, "last_working_date", None), "last_working_date"
        ),
    )


def _optional_date(value: object, name: str) -> date | None:
    if value is None:
        return None
    return _calendar_date(value, name)


def _require_employment_order(joining: date, last_working: date | None) -> None:
    if last_working is not None and last_working < joining:
        raise AccrualError("last_working_date is before date_of_joining")


def _leave_type(
    session: Session,
    leave_year: int,
    type_code: str,
    *,
    credit_method: str,
    credit_timing: str,
) -> nc_leave_type:
    policies = list(
        session.scalars(
            select(nc_leave_policy).where(
                nc_leave_policy.effective_from == date(leave_year, 1, 1)
            )
        ).all()
    )
    if len(policies) != 1:
        raise AccrualError("leave policy for 1 January of the leave year does not exist")
    leave_type = session.scalars(
        select(nc_leave_type).where(
            nc_leave_type.leave_policy_id == policies[0].leave_policy_id,
            nc_leave_type.type_code == type_code,
        )
    ).one_or_none()
    if leave_type is None:
        raise AccrualError("leave type does not exist")
    if leave_type.prorate_for_new_joiner is not True:
        raise AccrualError("leave type does not prorate for a new joiner")
    if leave_type.credit_method != credit_method or leave_type.credit_timing != credit_timing:
        raise AccrualError("leave type credit method does not match this command")
    return leave_type


def _find_snapshot(
    session: Session, job_code: uuid.UUID, type_code: str, leave_year: int
) -> nc_leave_balance | None:
    return session.scalars(
        select(nc_leave_balance).where(
            nc_leave_balance.job_code == job_code,
            nc_leave_balance.type_code == type_code,
            nc_leave_balance.leave_year == leave_year,
        )
    ).one_or_none()


def _bucket_by_key(
    session: Session, idempotency_key: str
) -> nc_leave_balance_bucket | None:
    return session.scalars(
        select(nc_leave_balance_bucket).where(
            nc_leave_balance_bucket.idempotency_key == idempotency_key
        )
    ).one_or_none()


def _outbox_by_key(session: Session, idempotency_key: str) -> nc_leave_outbox | None:
    return session.scalars(
        select(nc_leave_outbox).where(nc_leave_outbox.idempotency_key == idempotency_key)
    ).one_or_none()


def _credit_key(
    job_code: uuid.UUID, type_code: str, accrual_period: date, source: str
) -> str:
    if source == "upfront":
        return f"upfront:{job_code}:{type_code}:{accrual_period.year}"
    return f"accrual:{job_code}:{type_code}:{accrual_period.isoformat()}"


def _skipped(
    employee: nc_EmployeeDetails,
    type_code: str,
    leave_year: int,
    accrual_period: date,
    reason: str,
) -> AccrualOutcome:
    return AccrualOutcome(
        job_code=employee.job_code,
        type_code=type_code,
        leave_year=leave_year,
        accrual_period=accrual_period,
        quantity=ZERO,
        status="skipped",
        reason=reason,
    )


def _entitlement(leave_type: nc_leave_type) -> Decimal:
    amount = leave_type.annual_entitlement
    if type(amount) is not Decimal:
        raise AccrualError("annual entitlement must be a Decimal")
    return amount


def _quantity(value: object) -> Decimal:
    if type(value) is not Decimal:
        raise AccrualError("stored quantity must be a Decimal")
    return value


def _leave_year(leave_year: object) -> int:
    if type(leave_year) is not int:
        raise AccrualError("leave_year must be an integer")
    if leave_year < MIN_LEAVE_YEAR or leave_year > MAX_LEAVE_YEAR:
        raise AccrualError(
            f"leave_year must be from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    return leave_year


def _month_end(value: object) -> date:
    period = _calendar_date(value, "accrual_period")
    last_day = calendar.monthrange(period.year, period.month)[1]
    if period.day != last_day:
        raise AccrualError("accrual period must be the last day of the month")
    return period


def _calendar_date(value: object, name: str) -> date:
    if type(value) is not date:
        raise AccrualError(f"{name} must be a date")
    return value
