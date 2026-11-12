"""Leave balance snapshot and FIFO source buckets.

Not imported by the running API. ``models.leaves`` still owns the legacy
``nc_leave_balance`` mapping until cutover.
"""

import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Column,
    Computed,
    Date,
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


def _uuid_pk(name: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )


def _quantity(name: str, *, default_zero: bool) -> Column:
    if not default_zero:
        return Column(name, Numeric(8, 4), nullable=False)
    return Column(
        name,
        Numeric(8, 4),
        nullable=False,
        default=_ZERO,
        server_default=text("0"),
    )


class nc_leave_balance(Base):
    __tablename__ = "nc_leave_balance"
    __table_args__ = (
        CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_balance_type_code",
        ),
        CheckConstraint("leave_year >= 2000", name="ck_nc_leave_balance_year"),
        CheckConstraint(
            "credited_quantity >= 0 AND reserved_quantity >= 0 "
            "AND used_quantity >= 0 AND expired_quantity >= 0 "
            "AND transferred_quantity >= 0 AND written_off_quantity >= 0 "
            "AND carried_in_quantity >= 0",
            name="ck_nc_leave_balance_non_negative",
        ),
        CheckConstraint(
            "credited_quantity >= reserved_quantity + used_quantity "
            "+ expired_quantity + transferred_quantity + written_off_quantity",
            name="ck_nc_leave_balance_covers_components",
        ),
        UniqueConstraint(
            "job_code",
            "type_code",
            "leave_year",
            name="uq_nc_leave_balance_owner_year",
        ),
        Index("ix_nc_leave_balance_job_code", "job_code"),
    )

    leave_balance_id = _uuid_pk("leave_balance_id")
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
    credited_quantity = _quantity("credited_quantity", default_zero=True)
    reserved_quantity = _quantity("reserved_quantity", default_zero=True)
    used_quantity = _quantity("used_quantity", default_zero=True)
    expired_quantity = _quantity("expired_quantity", default_zero=True)
    transferred_quantity = _quantity("transferred_quantity", default_zero=True)
    written_off_quantity = _quantity("written_off_quantity", default_zero=True)
    carried_in_quantity = _quantity("carried_in_quantity", default_zero=True)
    available_quantity = Column(
        Numeric(8, 4),
        Computed(
            "credited_quantity - reserved_quantity - used_quantity "
            "- expired_quantity - transferred_quantity - written_off_quantity",
            persisted=True,
        ),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    buckets = relationship("nc_leave_balance_bucket", back_populates="balance")


class nc_leave_balance_bucket(Base):
    __tablename__ = "nc_leave_balance_bucket"
    __table_args__ = (
        CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_bucket_type_code",
        ),
        CheckConstraint("leave_year >= 2000", name="ck_nc_leave_bucket_year"),
        CheckConstraint(
            "source IN ('upfront', 'monthly_accrual', 'carry_forward', 'hr_adjustment')",
            name="ck_nc_leave_bucket_source",
        ),
        CheckConstraint(
            "original_quantity > 0 AND reserved_quantity >= 0 "
            "AND used_quantity >= 0 AND expired_quantity >= 0 "
            "AND transferred_quantity >= 0 AND written_off_quantity >= 0",
            name="ck_nc_leave_bucket_non_negative",
        ),
        CheckConstraint(
            "original_quantity >= reserved_quantity + used_quantity "
            "+ expired_quantity + transferred_quantity + written_off_quantity",
            name="ck_nc_leave_bucket_covers_components",
        ),
        CheckConstraint(
            "("
            "source = 'carry_forward' "
            "AND source_bucket_id IS NOT NULL "
            "AND source_credit_date IS NOT NULL "
            "AND applied_cap_quantity IS NOT NULL "
            "AND applied_cap_quantity >= 0 "
            "AND credit_date = make_date(leave_year, 1, 1)"
            ") OR ("
            "source <> 'carry_forward' "
            "AND source_bucket_id IS NULL "
            "AND source_credit_date IS NULL "
            "AND applied_cap_quantity IS NULL"
            ")",
            name="ck_nc_leave_bucket_carry_source",
        ),
        UniqueConstraint("idempotency_key", name="uq_nc_leave_bucket_idempotency"),
        Index(
            "uq_nc_leave_bucket_accrual_period",
            "job_code",
            "type_code",
            "leave_year",
            "accrual_period",
            unique=True,
            postgresql_where=text("accrual_period IS NOT NULL"),
        ),
        Index(
            "ix_nc_leave_bucket_fifo",
            "job_code",
            "type_code",
            "leave_year",
            "credit_date",
            "leave_balance_bucket_id",
        ),
    )

    leave_balance_bucket_id = _uuid_pk("leave_balance_bucket_id")
    leave_balance_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_balance.leave_balance_id", ondelete=_NO_ACTION),
        nullable=False,
    )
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
    source = Column(String(30), nullable=False)
    credit_date = Column(Date, nullable=False)
    expiry_date = Column(Date)
    accrual_period = Column(Date)
    original_quantity = _quantity("original_quantity", default_zero=False)
    reserved_quantity = _quantity("reserved_quantity", default_zero=True)
    used_quantity = _quantity("used_quantity", default_zero=True)
    expired_quantity = _quantity("expired_quantity", default_zero=True)
    transferred_quantity = _quantity("transferred_quantity", default_zero=True)
    written_off_quantity = _quantity("written_off_quantity", default_zero=True)
    available_quantity = Column(
        Numeric(8, 4),
        Computed(
            "original_quantity - reserved_quantity - used_quantity "
            "- expired_quantity - transferred_quantity - written_off_quantity",
            persisted=True,
        ),
        nullable=False,
    )
    expiry_processed_at = Column(DateTime(timezone=True))
    source_bucket_id = Column(
        UUID(as_uuid=True),
        ForeignKey(
            "nc_leave_balance_bucket.leave_balance_bucket_id",
            ondelete=_NO_ACTION,
        ),
    )
    source_credit_date = Column(Date)
    applied_cap_quantity = Column(Numeric(8, 4))
    idempotency_key = Column(String(150), nullable=False)
    created_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    balance = relationship("nc_leave_balance", back_populates="buckets")
    source_bucket = relationship(
        "nc_leave_balance_bucket",
        remote_side="nc_leave_balance_bucket.leave_balance_bucket_id",
        foreign_keys="nc_leave_balance_bucket.source_bucket_id",
        back_populates="carried_buckets",
    )
    carried_buckets = relationship(
        "nc_leave_balance_bucket",
        foreign_keys="nc_leave_balance_bucket.source_bucket_id",
        back_populates="source_bucket",
    )
    allocations = relationship(
        "nc_leave_allocation",
        back_populates="bucket",
        foreign_keys="nc_leave_allocation.leave_balance_bucket_id",
    )
    transactions = relationship(
        "nc_leave_transaction",
        back_populates="bucket",
        foreign_keys="nc_leave_transaction.leave_balance_bucket_id",
    )
