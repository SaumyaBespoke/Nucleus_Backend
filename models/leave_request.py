"""Leave requests, sessions, decisions, and cancellations.

Not imported by the running API. ``models.leaves`` still owns the legacy
``nc_leave_request`` mapping until cutover. Allocation, action, and
cancellation rows are insert-only: they have no ``updated_at``.
"""

import uuid
from decimal import Decimal

from sqlalchemy import (
    Boolean,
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
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from database import Base

_NO_ACTION = "NO ACTION"
_USER_ID = "nc_user.user_id"
_HALF = Decimal("0.5000")


def _uuid_pk(name: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        nullable=False,
    )


def _user_fk(name: str, *, nullable: bool) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        ForeignKey(_USER_ID, ondelete=_NO_ACTION),
        nullable=nullable,
    )


def _employee_fk(name: str) -> Column:
    return Column(
        name,
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code", ondelete=_NO_ACTION),
        nullable=False,
    )


def _created_at() -> Column:
    return Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class nc_leave_request(Base):
    __tablename__ = "nc_leave_request"
    __table_args__ = (
        CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_request_type_code",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'cancelled')",
            name="ck_nc_leave_request_status",
        ),
        CheckConstraint(
            "routed_to IN ('manager', 'hr')",
            name="ck_nc_leave_request_routed_to",
        ),
        CheckConstraint("end_date >= start_date", name="ck_nc_leave_request_date_order"),
        CheckConstraint(
            "NOT is_retroactive OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="ck_nc_leave_request_retroactive_reason",
        ),
        CheckConstraint(
            "NOT is_hr_exception OR "
            "(hr_exception_reason IS NOT NULL AND hr_exception_by IS NOT NULL)",
            name="ck_nc_leave_request_hr_exception",
        ),
        CheckConstraint(
            "(routed_to = 'manager' AND assigned_approver_user_id IS NOT NULL) "
            "OR (routed_to = 'hr' AND assigned_approver_user_id IS NULL)",
            name="ck_nc_leave_request_route_approver",
        ),
        CheckConstraint("total_quantity > 0", name="ck_nc_leave_request_quantity"),
        CheckConstraint(
            "(total_quantity * 2) = trunc(total_quantity * 2)",
            name="ck_nc_leave_request_half_day_multiple",
        ),
        CheckConstraint(
            "EXTRACT(YEAR FROM start_date) = leave_year "
            "AND EXTRACT(YEAR FROM end_date) = leave_year",
            name="ck_nc_leave_request_same_year",
        ),
        CheckConstraint(
            "reservation_cycle = 1",
            name="ck_nc_leave_request_cycle",
        ),
        Index("ix_nc_leave_request_employee_status", "job_code", "status"),
        Index("ix_nc_leave_request_approver", "assigned_approver_user_id", "status"),
    )

    leave_request_code = _uuid_pk("leave_request_code")
    job_code = _employee_fk("job_code")
    leave_policy_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_policy.leave_policy_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    leave_type_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_type.leave_type_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    type_code = Column(String(10), nullable=False)
    leave_year = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False)
    reason = Column(String(500))
    is_retroactive = Column(Boolean, nullable=False)
    retroactive_window_days = Column(Integer, nullable=False)
    is_hr_exception = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    hr_exception_reason = Column(String(500))
    hr_exception_by = _user_fk("hr_exception_by", nullable=True)
    routed_to = Column(String(20), nullable=False)
    assigned_approver_user_id = _user_fk("assigned_approver_user_id", nullable=True)
    submitted_by_user_id = _user_fk("submitted_by_user_id", nullable=False)
    submitted_at = _created_at()
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    total_quantity = Column(Numeric(8, 4), nullable=False)
    reservation_cycle = Column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    decided_at = Column(DateTime(timezone=True))

    days = relationship("nc_leave_request_day", back_populates="request")
    actions = relationship("nc_leave_request_action", back_populates="request")
    cancellations = relationship("nc_leave_cancellation", back_populates="request")


class nc_leave_request_day(Base):
    __tablename__ = "nc_leave_request_day"
    __table_args__ = (
        CheckConstraint(
            "session IN ('first_half', 'second_half')",
            name="ck_nc_leave_request_day_session",
        ),
        CheckConstraint(
            "quantity = 0.5000",
            name="ck_nc_leave_request_day_quantity",
        ),
        UniqueConstraint(
            "leave_request_code",
            "leave_date",
            "session",
            name="uq_nc_leave_request_day_session",
        ),
        Index(
            "uq_nc_leave_request_day_active_session",
            "job_code",
            "leave_date",
            "session",
            unique=True,
            postgresql_where=text("blocks_calendar = true"),
        ),
    )

    leave_request_day_id = _uuid_pk("leave_request_day_id")
    leave_request_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_request.leave_request_code", ondelete=_NO_ACTION),
        nullable=False,
    )
    job_code = _employee_fk("job_code")
    leave_date = Column(Date, nullable=False)
    session = Column(String(20), nullable=False)
    quantity = Column(
        Numeric(8, 4),
        nullable=False,
        default=_HALF,
        server_default=text("0.5000"),
    )
    blocks_calendar = Column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at = _created_at()

    request = relationship("nc_leave_request", back_populates="days")
    allocations = relationship(
        "nc_leave_allocation",
        back_populates="request_day",
        foreign_keys="nc_leave_allocation.leave_request_day_id",
    )
    cancellation_day = relationship(
        "nc_leave_cancellation_day",
        back_populates="request_day",
        uselist=False,
        foreign_keys="nc_leave_cancellation_day.leave_request_day_id",
    )


class nc_leave_request_action(Base):
    __tablename__ = "nc_leave_request_action"
    __table_args__ = (
        CheckConstraint(
            "action_type IN ('submit', 'approve', 'reject', 'hr_reverse')",
            name="ck_nc_leave_request_action_type",
        ),
        CheckConstraint(
            "actor_kind IN ('employee', 'manager', 'hr')",
            name="ck_nc_leave_request_action_actor",
        ),
        CheckConstraint(
            "action_type NOT IN ('reject', 'hr_reverse') "
            "OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="ck_nc_leave_request_action_reason",
        ),
        Index(
            "ix_nc_leave_request_action_request",
            "leave_request_code",
            "created_at",
        ),
    )

    leave_request_action_id = _uuid_pk("leave_request_action_id")
    leave_request_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_request.leave_request_code", ondelete=_NO_ACTION),
        nullable=False,
    )
    action_type = Column(String(30), nullable=False)
    actor_user_id = _user_fk("actor_user_id", nullable=False)
    actor_kind = Column(String(20), nullable=False)
    comment = Column(String(500))
    reason = Column(String(500))
    created_at = _created_at()

    request = relationship("nc_leave_request", back_populates="actions")


class nc_leave_cancellation(Base):
    __tablename__ = "nc_leave_cancellation"
    __table_args__ = (
        CheckConstraint(
            "actor_kind IN ('employee', 'hr')",
            name="ck_nc_leave_cancellation_actor",
        ),
        CheckConstraint(
            "actor_kind = 'hr' OR is_after_start = false",
            name="ck_nc_leave_cancellation_after_start",
        ),
        Index(
            "ix_nc_leave_cancellation_request",
            "leave_request_code",
            "created_at",
        ),
    )

    leave_cancellation_id = _uuid_pk("leave_cancellation_id")
    leave_request_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_request.leave_request_code", ondelete=_NO_ACTION),
        nullable=False,
    )
    requested_by_user_id = _user_fk("requested_by_user_id", nullable=False)
    actor_kind = Column(String(20), nullable=False)
    reason = Column(String(500), nullable=False)
    is_after_start = Column(Boolean, nullable=False)
    created_at = _created_at()

    request = relationship("nc_leave_request", back_populates="cancellations")
    days = relationship("nc_leave_cancellation_day", back_populates="cancellation")


class nc_leave_cancellation_day(Base):
    __tablename__ = "nc_leave_cancellation_day"
    __table_args__ = (
        CheckConstraint(
            "quantity = 0.5000",
            name="ck_nc_leave_cancellation_day_quantity",
        ),
        UniqueConstraint(
            "leave_request_day_id",
            name="uq_nc_leave_cancellation_day_once",
        ),
    )

    leave_cancellation_day_id = _uuid_pk("leave_cancellation_day_id")
    leave_cancellation_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_cancellation.leave_cancellation_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    leave_request_day_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_request_day.leave_request_day_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    quantity = Column(
        Numeric(8, 4),
        nullable=False,
        default=_HALF,
        server_default=text("0.5000"),
    )
    created_at = _created_at()

    cancellation = relationship("nc_leave_cancellation", back_populates="days")
    request_day = relationship(
        "nc_leave_request_day",
        back_populates="cancellation_day",
        foreign_keys="nc_leave_cancellation_day.leave_request_day_id",
    )
