"""Allocation map and append-only leave ledger.

Neither table has an update timestamp. A correction is a new ledger row.
"""

import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from database import Base

_NO_ACTION = "NO ACTION"
_ZERO = Decimal("0.0000")
_ENTRY_TYPES = (
    "upfront_credit",
    "monthly_accrual",
    "carry_forward_in",
    "carry_forward_out",
    "reservation",
    "reservation_release",
    "usage",
    "restoration",
    "expiry",
    "hr_adjustment",
    "reversal",
    "encashment",
)


def _uuid_pk(name: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )


def _optional_fk(name: str, target: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        ForeignKey(target, ondelete=_NO_ACTION),
        nullable=True,
    )


def _delta(name: str) -> Column:
    return Column(
        name,
        Numeric(8, 4),
        nullable=False,
        default=_ZERO,
        server_default=text("0"),
    )


class nc_leave_allocation(Base):
    __tablename__ = "nc_leave_allocation"
    __table_args__ = (
        CheckConstraint(
            "reservation_cycle = 1",
            name="ck_nc_leave_allocation_cycle",
        ),
        CheckConstraint(
            "quantity > 0 AND quantity <= 0.5",
            name="ck_nc_leave_allocation_quantity",
        ),
        UniqueConstraint(
            "leave_request_day_id",
            "leave_balance_bucket_id",
            "reservation_cycle",
            name="uq_nc_leave_allocation_cycle",
        ),
        Index("ix_nc_leave_allocation_bucket", "leave_balance_bucket_id"),
        Index(
            "ix_nc_leave_allocation_day_cycle",
            "leave_request_day_id",
            "reservation_cycle",
        ),
    )

    leave_allocation_id = _uuid_pk("leave_allocation_id")
    leave_request_day_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_request_day.leave_request_day_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    leave_balance_bucket_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "nc_leave_balance_bucket.leave_balance_bucket_id",
            ondelete=_NO_ACTION,
        ),
        nullable=False,
    )
    reservation_cycle = Column(Integer, nullable=False)
    quantity = Column(Numeric(8, 4), nullable=False)
    created_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    request_day = relationship(
        "nc_leave_request_day",
        back_populates="allocations",
        foreign_keys="nc_leave_allocation.leave_request_day_id",
    )
    bucket = relationship(
        "nc_leave_balance_bucket",
        back_populates="allocations",
        foreign_keys="nc_leave_allocation.leave_balance_bucket_id",
    )
    transactions = relationship(
        "nc_leave_transaction",
        back_populates="allocation",
        foreign_keys="nc_leave_transaction.leave_allocation_id",
    )


class nc_leave_transaction(Base):
    __tablename__ = "nc_leave_transaction"
    __table_args__ = (
        CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_transaction_type_code",
        ),
        CheckConstraint(
            "actor_kind IN ('system', 'employee', 'manager', 'hr')",
            name="ck_nc_leave_transaction_actor_kind",
        ),
        CheckConstraint(
            "(actor_kind = 'system' AND actor_user_id IS NULL) "
            "OR (actor_kind <> 'system' AND actor_user_id IS NOT NULL)",
            name="ck_nc_leave_transaction_actor",
        ),
        CheckConstraint(
            "entry_type IN (" + ", ".join(f"'{name}'" for name in _ENTRY_TYPES) + ")",
            name="ck_nc_leave_transaction_entry_type",
        ),
        CheckConstraint(
            "credited_delta <> 0 OR reserved_delta <> 0 OR used_delta <> 0 "
            "OR expired_delta <> 0 OR transferred_delta <> 0 "
            "OR written_off_delta <> 0",
            name="ck_nc_leave_transaction_delta",
        ),
        UniqueConstraint(
            "idempotency_key",
            name="uq_nc_leave_transaction_idempotency",
        ),
        Index(
            "ix_nc_leave_transaction_owner",
            "job_code",
            "type_code",
            "leave_year",
            "created_at",
        ),
        Index("ix_nc_leave_transaction_request", "leave_request_code"),
        Index("ix_nc_leave_transaction_bucket", "leave_balance_bucket_id"),
    )

    leave_transaction_id = _uuid_pk("leave_transaction_id")
    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code", ondelete=_NO_ACTION),
        nullable=False,
    )
    leave_type_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_type.leave_type_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    type_code = Column(String(10), nullable=False)
    leave_year = Column(Integer, nullable=False)
    leave_balance_bucket_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "nc_leave_balance_bucket.leave_balance_bucket_id",
            ondelete=_NO_ACTION,
        ),
        nullable=False,
    )
    leave_allocation_id = _optional_fk(
        "leave_allocation_id", "nc_leave_allocation.leave_allocation_id"
    )
    leave_request_action_id = _optional_fk(
        "leave_request_action_id", "nc_leave_request_action.leave_request_action_id"
    )
    leave_request_code = _optional_fk(
        "leave_request_code", "nc_leave_request.leave_request_code"
    )
    leave_request_day_id = _optional_fk(
        "leave_request_day_id", "nc_leave_request_day.leave_request_day_id"
    )
    leave_cancellation_id = _optional_fk(
        "leave_cancellation_id", "nc_leave_cancellation.leave_cancellation_id"
    )
    leave_cancellation_day_id = _optional_fk(
        "leave_cancellation_day_id",
        "nc_leave_cancellation_day.leave_cancellation_day_id",
    )
    reverses_transaction_id = _optional_fk(
        "reverses_transaction_id", "nc_leave_transaction.leave_transaction_id"
    )
    actor_user_id = _optional_fk("actor_user_id", "nc_user.user_id")
    actor_kind = Column(String(20), nullable=False)
    entry_type = Column(String(40), nullable=False)
    credited_delta = _delta("credited_delta")
    reserved_delta = _delta("reserved_delta")
    used_delta = _delta("used_delta")
    expired_delta = _delta("expired_delta")
    transferred_delta = _delta("transferred_delta")
    written_off_delta = _delta("written_off_delta")
    reason = Column(String(500))
    idempotency_key = Column(String(150), nullable=False)
    created_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    bucket = relationship(
        "nc_leave_balance_bucket",
        back_populates="transactions",
        foreign_keys="nc_leave_transaction.leave_balance_bucket_id",
    )
    allocation = relationship(
        "nc_leave_allocation",
        back_populates="transactions",
        foreign_keys="nc_leave_transaction.leave_allocation_id",
    )
    reverses_transaction = relationship(
        "nc_leave_transaction",
        remote_side="nc_leave_transaction.leave_transaction_id",
        foreign_keys="nc_leave_transaction.reverses_transaction_id",
        back_populates="reversing_transactions",
    )
    reversing_transactions = relationship(
        "nc_leave_transaction",
        foreign_keys="nc_leave_transaction.reverses_transaction_id",
        back_populates="reverses_transaction",
    )
