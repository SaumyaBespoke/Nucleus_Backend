"""Earned-leave position, the 60-day maximum and pending encashment.

The EL position is the employee's whole earned-leave holding across leave years: credited
minus used, expired, carried out, written off and encashed (``available + reserved`` on
each yearly balance; carried-out days leave the old year and arrive in the new one, so
nothing is counted twice). Days reserved by pending requests are still part of the
position until the request is approved (used) or released.

Pending encashment is never stored: it is ``max(0, position - 60)`` from the ledger, so
it falls automatically when leave is used and reaches zero at or below 60.

``lock=True`` locks the employee's EL balance rows (oldest year first), the same rows leave
requests and HR adjustments lock, so accrual, leave use and encashment are serialised per
employee. The caller owns the transaction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.leave_balance import nc_leave_balance
from services.leave.quantities import EL_MAX_BALANCE, pending_encashment, round_half_up

_ZERO = Decimal("0.0000")


@dataclass(frozen=True)
class ElPosition:
    job_code: uuid.UUID
    position: Decimal          # available + reserved, all leave years
    available: Decimal         # can be booked or encashed now
    reserved: Decimal          # held by pending requests
    maximum: Decimal           # EL_MAX_BALANCE
    pending_encashment: Decimal

    @property
    def encashable(self) -> Decimal:
        """Pending days that are not held by a pending leave request."""
        return min(self.pending_encashment, self.available)


def _q(value) -> Decimal:
    return Decimal(value if value is not None else 0)


def el_balances(session: Session, job_code: uuid.UUID, *, lock: bool) -> list[nc_leave_balance]:
    statement = (
        select(nc_leave_balance)
        .where(nc_leave_balance.job_code == job_code, nc_leave_balance.type_code == "EL")
        .order_by(nc_leave_balance.leave_year)
    )
    if lock and session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return list(session.scalars(statement).all())


def position_from(job_code: uuid.UUID, balances: list[nc_leave_balance]) -> ElPosition:
    available = sum((_q(row.available_quantity) for row in balances), _ZERO)
    reserved = sum((_q(row.reserved_quantity) for row in balances), _ZERO)
    position = round_half_up(available + reserved)
    return ElPosition(
        job_code=job_code,
        position=position,
        available=round_half_up(available),
        reserved=round_half_up(reserved),
        maximum=EL_MAX_BALANCE,
        pending_encashment=pending_encashment(position),
    )


def el_position(session: Session, job_code: uuid.UUID, *, lock: bool = False) -> ElPosition:
    balances = el_balances(session, job_code, lock=lock)
    if lock:
        session.flush()
    return position_from(job_code, balances)
