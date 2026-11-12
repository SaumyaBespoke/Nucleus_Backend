"""Policy, leave type, and company holiday tables.

These classes share ``database.Base`` with the rest of the application, but
the running API and Alembic do not import this module yet. Importing it in
the same process as ``models.leaves`` collides on table names that the new
schema reuses. Cutover replaces that legacy module.
"""

import uuid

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
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from database import Base

_USER_ID = "nc_user.user_id"
_NO_ACTION = "NO ACTION"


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


class nc_leave_policy(Base):
    __tablename__ = "nc_leave_policy"
    __table_args__ = (
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_nc_leave_policy_effective_range",
        ),
        CheckConstraint(
            "leave_year_start_month = 1",
            name="ck_nc_leave_policy_start_month",
        ),
        CheckConstraint(
            "leave_year_start_day = 1",
            name="ck_nc_leave_policy_start_day",
        ),
        CheckConstraint(
            "retroactive_window_days >= 0",
            name="ck_nc_leave_policy_retroactive_window",
        ),
        CheckConstraint(
            "approval_reminder_after_days IS NULL OR approval_reminder_after_days > 0",
            name="ck_nc_leave_policy_reminder_days",
        ),
        CheckConstraint(
            "outbox_max_attempts IS NULL OR outbox_max_attempts > 0",
            name="ck_nc_leave_policy_max_attempts",
        ),
        CheckConstraint(
            "outbox_backoff_seconds IS NULL OR outbox_backoff_seconds > 0",
            name="ck_nc_leave_policy_backoff_seconds",
        ),
        UniqueConstraint("version_number", name="uq_nc_leave_policy_version"),
        Index(
            "uq_nc_leave_policy_one_current",
            text("(true)"),
            unique=True,
            postgresql_where=text("effective_to IS NULL"),
        ),
    )

    leave_policy_id = _uuid_pk("leave_policy_id")
    version_number = Column(Integer, nullable=False)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    leave_year_start_month = Column(
        SmallInteger, nullable=False, default=1, server_default=text("1")
    )
    leave_year_start_day = Column(
        SmallInteger, nullable=False, default=1, server_default=text("1")
    )
    saturday_is_weekend = Column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sunday_is_weekend = Column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    retroactive_window_days = Column(
        Integer, nullable=False, default=7, server_default=text("7")
    )
    expiry_notice_lead_days = Column(JSONB)
    approval_reminder_after_days = Column(Integer)
    outbox_max_attempts = Column(Integer)
    outbox_backoff_seconds = Column(Integer)
    created_by = _user_fk("created_by", nullable=True)
    created_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    leave_types = relationship("nc_leave_type", back_populates="policy")


class nc_leave_type(Base):
    __tablename__ = "nc_leave_type"
    __table_args__ = (
        CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_type_code",
        ),
        CheckConstraint(
            "annual_entitlement >= 0",
            name="ck_nc_leave_type_entitlement",
        ),
        CheckConstraint(
            "credit_method IN ('upfront', 'monthly')",
            name="ck_nc_leave_type_credit_method",
        ),
        CheckConstraint(
            "credit_timing IN ('year_start', 'month_end')",
            name="ck_nc_leave_type_credit_timing",
        ),
        CheckConstraint(
            "(allow_carry_forward = false AND carry_forward_cap IS NULL) "
            "OR (allow_carry_forward = true AND carry_forward_cap IS NOT NULL "
            "AND carry_forward_cap >= 0)",
            name="ck_nc_leave_type_carry",
        ),
        CheckConstraint("is_paid = true", name="ck_nc_leave_type_paid"),
        UniqueConstraint(
            "leave_policy_id",
            "type_code",
            name="uq_nc_leave_type_policy_code",
        ),
    )

    leave_type_id = _uuid_pk("leave_type_id")
    leave_policy_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_leave_policy.leave_policy_id", ondelete=_NO_ACTION),
        nullable=False,
    )
    type_code = Column(String(10), nullable=False)
    display_name = Column(String(50), nullable=False)
    annual_entitlement = Column(Numeric(8, 4), nullable=False)
    credit_method = Column(String(20), nullable=False)
    prorate_for_new_joiner = Column(Boolean, nullable=False)
    credit_timing = Column(String(20), nullable=False)
    allow_carry_forward = Column(Boolean, nullable=False)
    carry_forward_cap = Column(Numeric(8, 4))
    expires_at_leave_year_end = Column(Boolean, nullable=False)
    is_paid = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    sort_order = Column(SmallInteger, nullable=False)

    policy = relationship("nc_leave_policy", back_populates="leave_types")


class nc_company_holiday(Base):
    __tablename__ = "nc_company_holiday"
    __table_args__ = (
        CheckConstraint(
            "(supersedes_holiday_id IS NULL AND correction_reason IS NULL) "
            "OR (supersedes_holiday_id IS NOT NULL AND correction_reason IS NOT NULL)",
            name="ck_nc_company_holiday_correction",
        ),
        Index(
            "uq_nc_company_holiday_current_date",
            "holiday_date",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    holiday_id = _uuid_pk("holiday_id")
    holiday_date = Column(Date, nullable=False)
    holiday_name = Column(String(100), nullable=False)
    is_current = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    supersedes_holiday_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_company_holiday.holiday_id", ondelete=_NO_ACTION),
    )
    correction_reason = Column(String(500))
    superseded_at = Column(DateTime(timezone=True))
    superseded_by = _user_fk("superseded_by", nullable=True)
    created_by = _user_fk("created_by", nullable=True)
    created_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    supersedes = relationship(
        "nc_company_holiday",
        remote_side="nc_company_holiday.holiday_id",
        foreign_keys="nc_company_holiday.supersedes_holiday_id",
        back_populates="replacements",
    )
    replacements = relationship(
        "nc_company_holiday",
        foreign_keys="nc_company_holiday.supersedes_holiday_id",
        back_populates="supersedes",
    )
