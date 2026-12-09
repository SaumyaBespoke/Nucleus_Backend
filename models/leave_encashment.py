"""Earned-leave accrual decisions and encashment tracking (HR policy effective 1 Sep 2026).

``nc_leave_accrual_assessment`` records every monthly accrual decision made under the
current policy (credited, or nothing credited because the employee was at the 60-day
maximum), with the inputs of the pro-rata calculation. One row per employee, type and
period makes the decision final: a rerun never credits a month twice and never credits a
month that was assessed at the maximum.

``nc_leave_encashment`` is the immutable history of HR Admins marking pending encashment
as encashed. Pending encashment itself is not stored: it is always
``max(0, EL position - 60)`` from the ledger. Each record's ledger rows are the
``encashment`` transactions keyed ``leave-encashment:{leave_encashment_id}:...``.
Nucleus does not pay anything; payment happens outside the system.

Rows are only ever inserted; nothing in the application updates or deletes them.
"""

import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base

_NO_ACTION = "NO ACTION"


class nc_leave_accrual_assessment(Base):
    __tablename__ = "nc_leave_accrual_assessment"
    __table_args__ = (
        CheckConstraint("type_code = 'EL'", name="ck_nc_leave_accrual_assessment_type"),
        CheckConstraint(
            "status IN ('credited', 'at_maximum')", name="ck_nc_leave_accrual_assessment_status"
        ),
        CheckConstraint(
            "days_in_month BETWEEN 28 AND 31 AND employed_days BETWEEN 1 AND days_in_month",
            name="ck_nc_leave_accrual_assessment_days",
        ),
        CheckConstraint(
            "prorated_quantity > 0 AND credited_quantity >= 0 "
            "AND credited_quantity <= prorated_quantity AND maximum_balance > 0",
            name="ck_nc_leave_accrual_assessment_quantities",
        ),
        CheckConstraint(
            "(status = 'credited' AND credited_quantity > 0 AND leave_balance_bucket_id IS NOT NULL) "
            "OR (status = 'at_maximum' AND credited_quantity = 0 AND leave_balance_bucket_id IS NULL)",
            name="ck_nc_leave_accrual_assessment_outcome",
        ),
        UniqueConstraint(
            "job_code", "type_code", "accrual_period", name="uq_nc_leave_accrual_assessment_period"
        ),
    )

    leave_accrual_assessment_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_code = Column(
        UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code", ondelete=_NO_ACTION), nullable=False
    )
    type_code = Column(String(10), nullable=False)
    leave_year = Column(Integer, nullable=False)
    accrual_period = Column(Date, nullable=False)
    employed_days = Column(Integer, nullable=False)
    days_in_month = Column(Integer, nullable=False)
    prorated_quantity = Column(Numeric(8, 4), nullable=False)
    position_before = Column(Numeric(8, 4), nullable=False)
    maximum_balance = Column(Numeric(8, 4), nullable=False)
    credited_quantity = Column(Numeric(8, 4), nullable=False)
    status = Column(String(20), nullable=False)
    leave_balance_bucket_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_balance_bucket.leave_balance_bucket_id", ondelete=_NO_ACTION),
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class nc_leave_encashment(Base):
    __tablename__ = "nc_leave_encashment"
    __table_args__ = (
        CheckConstraint("type_code = 'EL'", name="ck_nc_leave_encashment_type"),
        CheckConstraint(
            "quantity > 0 AND quantity <= pending_before AND maximum_balance > 0",
            name="ck_nc_leave_encashment_quantity",
        ),
        CheckConstraint(
            "position_after = position_before - quantity "
            "AND pending_after = pending_before - quantity AND pending_after >= 0",
            name="ck_nc_leave_encashment_arithmetic",
        ),
        UniqueConstraint("request_key", name="uq_nc_leave_encashment_request_key"),
        Index("ix_nc_leave_encashment_job_code", "job_code", "created_at"),
    )

    leave_encashment_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_code = Column(
        UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code", ondelete=_NO_ACTION), nullable=False
    )
    type_code = Column(String(10), nullable=False)
    quantity = Column(Numeric(8, 4), nullable=False)
    position_before = Column(Numeric(8, 4), nullable=False)
    pending_before = Column(Numeric(8, 4), nullable=False)
    position_after = Column(Numeric(8, 4), nullable=False)
    pending_after = Column(Numeric(8, 4), nullable=False)
    maximum_balance = Column(Numeric(8, 4), nullable=False)
    actor_user_id = Column(
        UUID(as_uuid=True), ForeignKey("nc_user.user_id", ondelete=_NO_ACTION), nullable=False
    )
    # Client- or confirmation-supplied key: the same request never encashes twice.
    request_key = Column(String(150), nullable=False)
    note = Column(String(500))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
