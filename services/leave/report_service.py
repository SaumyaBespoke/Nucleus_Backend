"""HR leave reports.

Balances, requests, and ledger lines are reads. CSV is produced with the
standard library. Central HR Admin access is required.

The caller owns the transaction. This module does not commit or roll it
back, and it does not insert or update leave rows.
"""

import csv
import io
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from utils.decimal_formatting import format_quantity

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.employeeDetails import nc_EmployeeDetails
from models.user import nc_user
from models.leave_balance import nc_leave_balance
from models.leave_ledger import nc_leave_transaction
from models.leave_request import nc_leave_request
from services.leave.balance_service import BalanceView, list_balances
import security
from services.leave.quantities import MAX_LEAVE_YEAR, MIN_LEAVE_YEAR

_TYPES = frozenset({"EL"})
_STATUSES = frozenset({"pending", "approved", "rejected", "cancelled"})


class ReportError(ValueError):
    """The report was refused."""

    status_code = 422


class ReportForbidden(ReportError):
    """The caller is not an HR Admin."""

    status_code = 403


class ReportNotFound(ReportError):
    """The employee does not exist."""

    status_code = 404


@dataclass(frozen=True, slots=True)
class BalanceReportRow:
    """One employee's stored balance for a type and year.

    Quantities come from ``list_balances``. Available quantity is the
    snapshot value that service already exposes.
    """

    job_code: uuid.UUID
    employee_name: str | None
    leave_balance_id: uuid.UUID
    type_code: str
    display_name: str
    leave_year: int
    entitled_quantity: Decimal
    accrued_quantity: Decimal
    credited_quantity: Decimal
    carried_in_quantity: Decimal
    reserved_quantity: Decimal
    used_quantity: Decimal
    expired_quantity: Decimal
    transferred_quantity: Decimal
    written_off_quantity: Decimal
    available_quantity: Decimal


@dataclass(frozen=True, slots=True)
class RequestReportRow:
    """One leave request header."""

    leave_request_code: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    status: str
    routed_to: str
    assigned_approver_user_id: uuid.UUID | None
    submitted_by_user_id: uuid.UUID
    start_date: date
    end_date: date
    total_quantity: Decimal
    submitted_at: datetime
    is_hr_exception: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class HrRequestIdentityRow:
    """One HR request row with only the employee identity fields safe for HR review."""

    request: RequestReportRow
    employee_name: str | None
    employee_email: str | None
    employee_code: int | None


@dataclass(frozen=True, slots=True)
class LedgerReportRow:
    """One append-only ledger line."""

    leave_transaction_id: uuid.UUID
    job_code: uuid.UUID
    type_code: str
    leave_year: int
    entry_type: str
    credited_delta: Decimal
    reserved_delta: Decimal
    used_delta: Decimal
    expired_delta: Decimal
    transferred_delta: Decimal
    written_off_delta: Decimal
    actor_kind: str
    actor_user_id: uuid.UUID | None
    leave_request_code: uuid.UUID | None
    leave_balance_bucket_id: uuid.UUID
    idempotency_key: str
    reason: str | None
    created_at: datetime


def balance_report(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    leave_year: int,
    type_code: str | None = None,
) -> tuple[BalanceReportRow, ...]:
    """Return balance rows for leave_year.

    type_code limits the rows to EL. Employees with
    no snapshot are omitted.
    """
    _require_reviewer(session, actor_user_id)
    year = _year(leave_year)
    selected = _optional_type(type_code)

    job_codes = session.scalars(
        select(nc_leave_balance.job_code)
        .where(nc_leave_balance.leave_year == year)
        .distinct()
        .order_by(nc_leave_balance.job_code)
    ).all()

    rows: list[BalanceReportRow] = []

    for job_code in job_codes:
        employee = session.execute(
            select(
                nc_EmployeeDetails.full_name,
                nc_EmployeeDetails.first_name,
                nc_EmployeeDetails.middle_name,
                nc_EmployeeDetails.last_name,
            ).where(
                nc_EmployeeDetails.job_code == job_code,
                nc_EmployeeDetails.deleted.is_(False),
            )
        ).first()

        employee_name = None
        if employee is not None:
            full_name, first_name, middle_name, last_name = employee
            employee_name = (full_name or "").strip() or " ".join(
                part.strip()
                for part in (first_name, middle_name, last_name)
                if part and part.strip()
            ) or None

        for view in list_balances(
            session,
            job_code=job_code,
            leave_year=year,
        ):
            if selected is None or view.type_code == selected:
                rows.append(
                    _balance_row(
                        view,
                        employee_name=employee_name,
                    )
                )

    return tuple(rows)


def request_report(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    leave_year: int,
    status: str | None = None,
) -> tuple[RequestReportRow, ...]:
    """Return request headers for ``leave_year``.

    ``status`` limits the rows to one request status. The header is not
    changed.
    """

    _require_reviewer(session, actor_user_id)
    year = _year(leave_year)
    selected = _optional_status(status)
    statement = select(nc_leave_request).where(nc_leave_request.leave_year == year)
    if selected is not None:
        statement = statement.where(nc_leave_request.status == selected)
    statement = statement.order_by(
        nc_leave_request.start_date,
        nc_leave_request.leave_request_code,
    )
    return tuple(_request_row(row) for row in session.scalars(statement).all())


def request_report_with_identity(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    leave_year: int,
    status: str | None = None,
) -> tuple[HrRequestIdentityRow, ...]:
    """Return HR request rows with identity resolved through the employee profile.

    The request's job_code is the identity link. submitted_by_user_id is not
    treated as the employee identity. Missing or inactive profile/user rows
    leave the request visible with null identity fields.
    """
    _require_reviewer(session, actor_user_id)
    year = _year(leave_year)
    selected = _optional_status(status)

    statement = (
        select(
            nc_leave_request,
            nc_EmployeeDetails.full_name,
            nc_EmployeeDetails.first_name,
            nc_EmployeeDetails.middle_name,
            nc_EmployeeDetails.last_name,
            nc_EmployeeDetails.employee_code,
            nc_user.emailID,
        )
        .outerjoin(
            nc_EmployeeDetails,
            (nc_EmployeeDetails.job_code == nc_leave_request.job_code)
            & (nc_EmployeeDetails.deleted.is_(False)),
        )
        .outerjoin(
            nc_user,
            (nc_user.user_id == nc_EmployeeDetails.user_id)
            & (nc_user.deleted.is_(False)),
        )
        .where(nc_leave_request.leave_year == year)
    )
    if selected is not None:
        statement = statement.where(nc_leave_request.status == selected)

    statement = statement.order_by(
        nc_leave_request.start_date,
        nc_leave_request.leave_request_code,
    )

    result = []
    for row in session.execute(statement).all():
        request = _request_row(row[0])
        full_name, first_name, middle_name, last_name = row[1:5]
        employee_name = (full_name or "").strip() or " ".join(
            part.strip()
            for part in (first_name, middle_name, last_name)
            if part and part.strip()
        )
        result.append(
            HrRequestIdentityRow(
                request=request,
                employee_name=employee_name or None,
                employee_email=row[6],
                employee_code=row[5],
            )
        )
    return tuple(result)


def ledger_report(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    leave_year: int,
) -> tuple[LedgerReportRow, ...]:
    """Return ledger lines for one employee and year, oldest first."""

    _require_reviewer(session, actor_user_id)
    job_code = _employee(session, job_code)
    year = _year(leave_year)
    rows = session.scalars(
        select(nc_leave_transaction)
        .where(
            nc_leave_transaction.job_code == job_code,
            nc_leave_transaction.leave_year == year,
        )
        .order_by(
            nc_leave_transaction.created_at,
            nc_leave_transaction.leave_transaction_id,
        )
    ).all()
    return tuple(_ledger_row(row) for row in rows)


def balance_report_csv(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    leave_year: int,
    type_code: str | None = None,
) -> str:
    """Return the balance report as CSV text."""

    rows = balance_report(
        session,
        actor_user_id=actor_user_id,
        leave_year=leave_year,
        type_code=type_code,
    )
    return _csv(
        (
            "job_code",
            "employee_name",
            "leave_balance_id",
            "type_code",
            "display_name",
            "leave_year",
            "entitled_quantity",
            "accrued_quantity",
            "credited_quantity",
            "carried_in_quantity",
            "reserved_quantity",
            "used_quantity",
            "expired_quantity",
            "transferred_quantity",
            "written_off_quantity",
            "available_quantity",
        ),
        (
            (
                row.job_code,
                row.employee_name,
                row.leave_balance_id,
                row.type_code,
                row.display_name,
                row.leave_year,
                row.entitled_quantity,
                row.accrued_quantity,
                row.credited_quantity,
                row.carried_in_quantity,
                row.reserved_quantity,
                row.used_quantity,
                row.expired_quantity,
                row.transferred_quantity,
                row.written_off_quantity,
                row.available_quantity,
            )
            for row in rows
        ),
    )


def request_report_csv(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    leave_year: int,
    status: str | None = None,
) -> str:
    """Return the request report as CSV text."""

    rows = request_report(
        session,
        actor_user_id=actor_user_id,
        leave_year=leave_year,
        status=status,
    )
    return _csv(
        (
            "leave_request_code",
            "job_code",
            "type_code",
            "leave_year",
            "status",
            "routed_to",
            "assigned_approver_user_id",
            "submitted_by_user_id",
            "start_date",
            "end_date",
            "total_quantity",
            "submitted_at",
            "is_hr_exception",
        ),
        (
            (
                row.leave_request_code,
                row.job_code,
                row.type_code,
                row.leave_year,
                row.status,
                row.routed_to,
                row.assigned_approver_user_id,
                row.submitted_by_user_id,
                row.start_date,
                row.end_date,
                row.total_quantity,
                row.submitted_at,
                row.is_hr_exception,
            )
            for row in rows
        ),
    )


def ledger_report_csv(
    session: Session,
    *,
    actor_user_id: uuid.UUID,
    job_code: uuid.UUID,
    leave_year: int,
) -> str:
    """Return the ledger report as CSV text."""

    rows = ledger_report(
        session,
        actor_user_id=actor_user_id,
        job_code=job_code,
        leave_year=leave_year,
    )
    return _csv(
        (
            "leave_transaction_id",
            "job_code",
            "type_code",
            "leave_year",
            "entry_type",
            "credited_delta",
            "reserved_delta",
            "used_delta",
            "expired_delta",
            "transferred_delta",
            "written_off_delta",
            "actor_kind",
            "actor_user_id",
            "leave_request_code",
            "leave_balance_bucket_id",
            "idempotency_key",
            "reason",
            "created_at",
        ),
        (
            (
                row.leave_transaction_id,
                row.job_code,
                row.type_code,
                row.leave_year,
                row.entry_type,
                row.credited_delta,
                row.reserved_delta,
                row.used_delta,
                row.expired_delta,
                row.transferred_delta,
                row.written_off_delta,
                row.actor_kind,
                row.actor_user_id,
                row.leave_request_code,
                row.leave_balance_bucket_id,
                row.idempotency_key,
                row.reason,
                row.created_at,
            )
            for row in rows
        ),
    )


def _require_reviewer(session: Session, actor_user_id: uuid.UUID) -> uuid.UUID:
    actor_user_id = _uuid(actor_user_id, "actor_user_id")
    security.lock_hr_admin(session, actor_user_id, ReportForbidden)
    return actor_user_id


def _employee(session: Session, job_code: uuid.UUID) -> uuid.UUID:
    job_code = _uuid(job_code, "job_code")
    if session.get(nc_EmployeeDetails, job_code) is None:
        raise ReportNotFound("employee does not exist")
    return job_code


def _balance_row(
    view: BalanceView,
    *,
    employee_name: str | None = None,
) -> BalanceReportRow:
    return BalanceReportRow(
        job_code=view.job_code,
        employee_name=employee_name,
        leave_balance_id=view.leave_balance_id,
        type_code=view.type_code,
        display_name=view.display_name,
        leave_year=view.leave_year,
        entitled_quantity=view.entitled_quantity,
        accrued_quantity=view.accrued_quantity,
        credited_quantity=view.credited_quantity,
        carried_in_quantity=view.carried_in_quantity,
        reserved_quantity=view.reserved_quantity,
        used_quantity=view.used_quantity,
        expired_quantity=view.expired_quantity,
        transferred_quantity=view.transferred_quantity,
        written_off_quantity=view.written_off_quantity,
        available_quantity=view.available_quantity,
    )


def _request_row(row: nc_leave_request) -> RequestReportRow:
    return RequestReportRow(
        leave_request_code=row.leave_request_code,
        job_code=row.job_code,
        type_code=row.type_code,
        leave_year=row.leave_year,
        status=row.status,
        routed_to=row.routed_to,
        assigned_approver_user_id=row.assigned_approver_user_id,
        submitted_by_user_id=row.submitted_by_user_id,
        start_date=row.start_date,
        end_date=row.end_date,
        total_quantity=row.total_quantity,
        submitted_at=row.submitted_at,
        is_hr_exception=row.is_hr_exception,
        reason=row.reason,
    )


def _ledger_row(row: nc_leave_transaction) -> LedgerReportRow:
    return LedgerReportRow(
        leave_transaction_id=row.leave_transaction_id,
        job_code=row.job_code,
        type_code=row.type_code,
        leave_year=row.leave_year,
        entry_type=row.entry_type,
        credited_delta=row.credited_delta,
        reserved_delta=row.reserved_delta,
        used_delta=row.used_delta,
        expired_delta=row.expired_delta,
        transferred_delta=row.transferred_delta,
        written_off_delta=row.written_off_delta,
        actor_kind=row.actor_kind,
        actor_user_id=row.actor_user_id,
        leave_request_code=row.leave_request_code,
        leave_balance_bucket_id=row.leave_balance_bucket_id,
        idempotency_key=row.idempotency_key,
        reason=row.reason,
        created_at=row.created_at,
    )


def _csv(headers: tuple[str, ...], rows) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_cell(value) for value in row])
    return buffer.getvalue()


def _cell(value: object) -> str:
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is Decimal:
        return format_quantity(value)
    if type(value) is uuid.UUID:
        return str(value)
    if type(value) is datetime or type(value) is date:
        return value.isoformat()
    return str(value)


def _year(value: object) -> int:
    if type(value) is not int or value < MIN_LEAVE_YEAR or value > MAX_LEAVE_YEAR:
        raise ReportError(
            f"leave_year must be an integer from {MIN_LEAVE_YEAR} to {MAX_LEAVE_YEAR}"
        )
    return value


def _optional_type(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or value not in _TYPES:
        raise ReportError("type_code must be EL")
    return value


def _optional_status(value: object) -> str | None:
    if value is None:
        return None
    if type(value) is not str or value not in _STATUSES:
        raise ReportError("status must be pending, approved, rejected, or cancelled")
    return value


def _uuid(value: object, name: str) -> uuid.UUID:
    if type(value) is not uuid.UUID:
        raise ReportError(f"{name} must be a UUID")
    return value
