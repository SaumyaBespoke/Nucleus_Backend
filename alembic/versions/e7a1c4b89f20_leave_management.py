"""leave management cutover

Revision ID: e7a1c4b89f20
Revises: b7e3c1a09f21
Create Date: 2026-11-18 15:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "e7a1c4b89f20"
down_revision: Union[str, Sequence[str], None] = "b7e3c1a09f21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NO_ACTION = "NO ACTION"
_BALANCE_AVAILABLE = (
    "credited_quantity - reserved_quantity - used_quantity "
    "- expired_quantity - transferred_quantity - written_off_quantity"
)
_BUCKET_AVAILABLE = (
    "original_quantity - reserved_quantity - used_quantity "
    "- expired_quantity - transferred_quantity - written_off_quantity"
)
def upgrade() -> None:
    """Replace the legacy leave tables with the Phase 13 ledger."""
    op.add_column(
        "nc_employee_details",
        sa.Column("reporting_manager_user_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "nc_employee_details_reporting_manager_user_id_fkey",
        "nc_employee_details",
        "nc_user",
        ["reporting_manager_user_id"],
        ["user_id"],
        ondelete=_NO_ACTION,
    )
    op.create_index(
        "ix_nc_employee_details_reporting_manager_user_id",
        "nc_employee_details",
        ["reporting_manager_user_id"],
        unique=False,
    )
    op.add_column(
        "nc_employee_details",
        sa.Column("date_of_joining", sa.Date(), nullable=True),
    )
    op.add_column(
        "nc_employee_details",
        sa.Column("last_working_date", sa.Date(), nullable=True),
    )
    op.create_check_constraint(
        "ck_nc_employee_details_employment_dates",
        "nc_employee_details",
        "last_working_date IS NULL OR date_of_joining IS NULL "
        "OR last_working_date >= date_of_joining",
    )

    op.drop_table("nc_leave_request")
    op.drop_table("nc_leave_balance")

    op.create_table(
        "nc_leave_policy",
        sa.Column("leave_policy_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.Column(
            "leave_year_start_month",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "leave_year_start_day",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "saturday_is_weekend",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "sunday_is_weekend",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "retroactive_window_days",
            sa.Integer(),
            server_default=sa.text("7"),
            nullable=False,
        ),
        sa.Column("expiry_notice_lead_days", postgresql.JSONB(), nullable=True),
        sa.Column("approval_reminder_after_days", sa.Integer(), nullable=True),
        sa.Column("outbox_max_attempts", sa.Integer(), nullable=True),
        sa.Column("outbox_backoff_seconds", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_nc_leave_policy_effective_range",
        ),
        sa.CheckConstraint(
            "leave_year_start_month = 1",
            name="ck_nc_leave_policy_start_month",
        ),
        sa.CheckConstraint(
            "leave_year_start_day = 1",
            name="ck_nc_leave_policy_start_day",
        ),
        sa.CheckConstraint(
            "retroactive_window_days >= 0",
            name="ck_nc_leave_policy_retroactive_window",
        ),
        sa.CheckConstraint(
            "approval_reminder_after_days IS NULL OR approval_reminder_after_days > 0",
            name="ck_nc_leave_policy_reminder_days",
        ),
        sa.CheckConstraint(
            "outbox_max_attempts IS NULL OR outbox_max_attempts > 0",
            name="ck_nc_leave_policy_max_attempts",
        ),
        sa.CheckConstraint(
            "outbox_backoff_seconds IS NULL OR outbox_backoff_seconds > 0",
            name="ck_nc_leave_policy_backoff_seconds",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
        sa.UniqueConstraint("version_number", name="uq_nc_leave_policy_version"),
    )
    op.create_index(
        "uq_nc_leave_policy_one_current",
        "nc_leave_policy",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("effective_to IS NULL"),
    )

    op.create_table(
        "nc_leave_type",
        sa.Column("leave_type_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("leave_policy_id", sa.UUID(), nullable=False),
        sa.Column("type_code", sa.String(length=10), nullable=False),
        sa.Column("display_name", sa.String(length=50), nullable=False),
        sa.Column("annual_entitlement", sa.Numeric(8, 4), nullable=False),
        sa.Column("credit_method", sa.String(length=20), nullable=False),
        sa.Column("prorate_for_new_joiner", sa.Boolean(), nullable=False),
        sa.Column("credit_timing", sa.String(length=20), nullable=False),
        sa.Column("allow_carry_forward", sa.Boolean(), nullable=False),
        sa.Column("carry_forward_cap", sa.Numeric(8, 4), nullable=True),
        sa.Column("expires_at_leave_year_end", sa.Boolean(), nullable=False),
        sa.Column(
            "is_paid",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("sort_order", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_type_code",
        ),
        sa.CheckConstraint(
            "annual_entitlement >= 0",
            name="ck_nc_leave_type_entitlement",
        ),
        sa.CheckConstraint(
            "credit_method IN ('upfront', 'monthly')",
            name="ck_nc_leave_type_credit_method",
        ),
        sa.CheckConstraint(
            "credit_timing IN ('year_start', 'month_end')",
            name="ck_nc_leave_type_credit_timing",
        ),
        sa.CheckConstraint(
            "(allow_carry_forward = false AND carry_forward_cap IS NULL) "
            "OR (allow_carry_forward = true AND carry_forward_cap IS NOT NULL "
            "AND carry_forward_cap >= 0)",
            name="ck_nc_leave_type_carry",
        ),
        sa.CheckConstraint("is_paid = true", name="ck_nc_leave_type_paid"),
        sa.ForeignKeyConstraint(
            ["leave_policy_id"],
            ["nc_leave_policy.leave_policy_id"],
            ondelete=_NO_ACTION,
        ),
        sa.UniqueConstraint(
            "leave_policy_id",
            "type_code",
            name="uq_nc_leave_type_policy_code",
        ),
    )

    op.create_table(
        "nc_company_holiday",
        sa.Column("holiday_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("holiday_name", sa.String(length=100), nullable=False),
        sa.Column(
            "is_current",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("supersedes_holiday_id", sa.UUID(), nullable=True),
        sa.Column("correction_reason", sa.String(length=500), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by", sa.UUID(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(supersedes_holiday_id IS NULL AND correction_reason IS NULL) "
            "OR (supersedes_holiday_id IS NOT NULL AND correction_reason IS NOT NULL)",
            name="ck_nc_company_holiday_correction",
        ),
        sa.ForeignKeyConstraint(
            ["supersedes_holiday_id"],
            ["nc_company_holiday.holiday_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
    )
    op.create_index(
        "uq_nc_company_holiday_current_date",
        "nc_company_holiday",
        ["holiday_date"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )

    op.create_table(
        "nc_leave_balance",
        sa.Column("leave_balance_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_type_id", sa.UUID(), nullable=False),
        sa.Column("type_code", sa.String(length=10), nullable=False),
        sa.Column("leave_year", sa.Integer(), nullable=False),
        sa.Column(
            "credited_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "reserved_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "used_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "expired_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "transferred_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "written_off_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "carried_in_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "available_quantity",
            sa.Numeric(8, 4),
            sa.Computed(_BALANCE_AVAILABLE, persisted=True),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_balance_type_code",
        ),
        sa.CheckConstraint("leave_year >= 2000", name="ck_nc_leave_balance_year"),
        sa.CheckConstraint(
            "credited_quantity >= 0 AND reserved_quantity >= 0 "
            "AND used_quantity >= 0 AND expired_quantity >= 0 "
            "AND transferred_quantity >= 0 AND written_off_quantity >= 0 "
            "AND carried_in_quantity >= 0",
            name="ck_nc_leave_balance_non_negative",
        ),
        sa.CheckConstraint(
            "credited_quantity >= reserved_quantity + used_quantity "
            "+ expired_quantity + transferred_quantity + written_off_quantity",
            name="ck_nc_leave_balance_covers_components",
        ),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_type_id"], ["nc_leave_type.leave_type_id"], ondelete=_NO_ACTION
        ),
        sa.UniqueConstraint(
            "job_code",
            "type_code",
            "leave_year",
            name="uq_nc_leave_balance_owner_year",
        ),
    )
    op.create_index(
        "ix_nc_leave_balance_job_code",
        "nc_leave_balance",
        ["job_code"],
        unique=False,
    )

    op.create_table(
        "nc_leave_balance_bucket",
        sa.Column(
            "leave_balance_bucket_id", sa.UUID(), primary_key=True, nullable=False
        ),
        sa.Column("leave_balance_id", sa.UUID(), nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_type_id", sa.UUID(), nullable=False),
        sa.Column("type_code", sa.String(length=10), nullable=False),
        sa.Column("leave_year", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=30), nullable=False),
        sa.Column("credit_date", sa.Date(), nullable=False),
        sa.Column("expiry_date", sa.Date(), nullable=True),
        sa.Column("accrual_period", sa.Date(), nullable=True),
        sa.Column("original_quantity", sa.Numeric(8, 4), nullable=False),
        sa.Column(
            "reserved_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "used_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "expired_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "transferred_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "written_off_quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "available_quantity",
            sa.Numeric(8, 4),
            sa.Computed(_BUCKET_AVAILABLE, persisted=True),
            nullable=False,
        ),
        sa.Column("expiry_processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_bucket_id", sa.UUID(), nullable=True),
        sa.Column("source_credit_date", sa.Date(), nullable=True),
        sa.Column("applied_cap_quantity", sa.Numeric(8, 4), nullable=True),
        sa.Column("idempotency_key", sa.String(length=150), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_bucket_type_code",
        ),
        sa.CheckConstraint("leave_year >= 2000", name="ck_nc_leave_bucket_year"),
        sa.CheckConstraint(
            "source IN ('upfront', 'monthly_accrual', 'carry_forward', 'hr_adjustment')",
            name="ck_nc_leave_bucket_source",
        ),
        sa.CheckConstraint(
            "original_quantity > 0 AND reserved_quantity >= 0 "
            "AND used_quantity >= 0 AND expired_quantity >= 0 "
            "AND transferred_quantity >= 0 AND written_off_quantity >= 0",
            name="ck_nc_leave_bucket_non_negative",
        ),
        sa.CheckConstraint(
            "original_quantity >= reserved_quantity + used_quantity "
            "+ expired_quantity + transferred_quantity + written_off_quantity",
            name="ck_nc_leave_bucket_covers_components",
        ),
        sa.CheckConstraint(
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
        sa.ForeignKeyConstraint(
            ["leave_balance_id"],
            ["nc_leave_balance.leave_balance_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_type_id"], ["nc_leave_type.leave_type_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["source_bucket_id"],
            ["nc_leave_balance_bucket.leave_balance_bucket_id"],
            ondelete=_NO_ACTION,
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_nc_leave_bucket_idempotency"
        ),
    )
    op.create_index(
        "uq_nc_leave_bucket_accrual_period",
        "nc_leave_balance_bucket",
        ["job_code", "type_code", "leave_year", "accrual_period"],
        unique=True,
        postgresql_where=sa.text("accrual_period IS NOT NULL"),
    )
    op.create_index(
        "ix_nc_leave_bucket_fifo",
        "nc_leave_balance_bucket",
        [
            "job_code",
            "type_code",
            "leave_year",
            "credit_date",
            "leave_balance_bucket_id",
        ],
        unique=False,
    )

    op.create_table(
        "nc_leave_request",
        sa.Column("leave_request_code", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_policy_id", sa.UUID(), nullable=False),
        sa.Column("leave_type_id", sa.UUID(), nullable=False),
        sa.Column("type_code", sa.String(length=10), nullable=False),
        sa.Column("leave_year", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("is_retroactive", sa.Boolean(), nullable=False),
        sa.Column("retroactive_window_days", sa.Integer(), nullable=False),
        sa.Column(
            "is_hr_exception",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("hr_exception_reason", sa.String(length=500), nullable=True),
        sa.Column("hr_exception_by", sa.UUID(), nullable=True),
        sa.Column("routed_to", sa.String(length=20), nullable=False),
        sa.Column("assigned_approver_user_id", sa.UUID(), nullable=True),
        sa.Column("submitted_by_user_id", sa.UUID(), nullable=False),
        sa.Column(
            "submitted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("total_quantity", sa.Numeric(8, 4), nullable=False),
        sa.Column(
            "reservation_cycle",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_request_type_code",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'cancelled')",
            name="ck_nc_leave_request_status",
        ),
        sa.CheckConstraint(
            "routed_to IN ('manager', 'hr')",
            name="ck_nc_leave_request_routed_to",
        ),
        sa.CheckConstraint(
            "end_date >= start_date", name="ck_nc_leave_request_date_order"
        ),
        sa.CheckConstraint(
            "NOT is_retroactive OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="ck_nc_leave_request_retroactive_reason",
        ),
        sa.CheckConstraint(
            "NOT is_hr_exception OR "
            "(hr_exception_reason IS NOT NULL AND hr_exception_by IS NOT NULL)",
            name="ck_nc_leave_request_hr_exception",
        ),
        sa.CheckConstraint(
            "(routed_to = 'manager' AND assigned_approver_user_id IS NOT NULL) "
            "OR (routed_to = 'hr' AND assigned_approver_user_id IS NULL)",
            name="ck_nc_leave_request_route_approver",
        ),
        sa.CheckConstraint("total_quantity > 0", name="ck_nc_leave_request_quantity"),
        sa.CheckConstraint(
            "(total_quantity * 2) = trunc(total_quantity * 2)",
            name="ck_nc_leave_request_half_day_multiple",
        ),
        sa.CheckConstraint(
            "EXTRACT(YEAR FROM start_date) = leave_year "
            "AND EXTRACT(YEAR FROM end_date) = leave_year",
            name="ck_nc_leave_request_same_year",
        ),
        sa.CheckConstraint(
            "reservation_cycle = 1",
            name="ck_nc_leave_request_cycle",
        ),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_policy_id"],
            ["nc_leave_policy.leave_policy_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_type_id"], ["nc_leave_type.leave_type_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["hr_exception_by"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["assigned_approver_user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by_user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
    )
    op.create_index(
        "ix_nc_leave_request_employee_status",
        "nc_leave_request",
        ["job_code", "status"],
        unique=False,
    )
    op.create_index(
        "ix_nc_leave_request_approver",
        "nc_leave_request",
        ["assigned_approver_user_id", "status"],
        unique=False,
    )

    op.create_table(
        "nc_leave_request_day",
        sa.Column("leave_request_day_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("leave_request_code", sa.UUID(), nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_date", sa.Date(), nullable=False),
        sa.Column("session", sa.String(length=20), nullable=False),
        sa.Column(
            "quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0.5000"),
            nullable=False,
        ),
        sa.Column(
            "blocks_calendar",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "session IN ('first_half', 'second_half')",
            name="ck_nc_leave_request_day_session",
        ),
        sa.CheckConstraint(
            "quantity = 0.5000",
            name="ck_nc_leave_request_day_quantity",
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_code"],
            ["nc_leave_request.leave_request_code"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete=_NO_ACTION
        ),
        sa.UniqueConstraint(
            "leave_request_code",
            "leave_date",
            "session",
            name="uq_nc_leave_request_day_session",
        ),
    )
    op.create_index(
        "uq_nc_leave_request_day_active_session",
        "nc_leave_request_day",
        ["job_code", "leave_date", "session"],
        unique=True,
        postgresql_where=sa.text("blocks_calendar = true"),
    )

    op.create_table(
        "nc_leave_allocation",
        sa.Column("leave_allocation_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("leave_request_day_id", sa.UUID(), nullable=False),
        sa.Column("leave_balance_bucket_id", sa.UUID(), nullable=False),
        sa.Column("reservation_cycle", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Numeric(8, 4), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "reservation_cycle = 1",
            name="ck_nc_leave_allocation_cycle",
        ),
        sa.CheckConstraint(
            "quantity > 0 AND quantity <= 0.5",
            name="ck_nc_leave_allocation_quantity",
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_day_id"],
            ["nc_leave_request_day.leave_request_day_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_balance_bucket_id"],
            ["nc_leave_balance_bucket.leave_balance_bucket_id"],
            ondelete=_NO_ACTION,
        ),
        sa.UniqueConstraint(
            "leave_request_day_id",
            "leave_balance_bucket_id",
            "reservation_cycle",
            name="uq_nc_leave_allocation_cycle",
        ),
    )
    op.create_index(
        "ix_nc_leave_allocation_bucket",
        "nc_leave_allocation",
        ["leave_balance_bucket_id"],
        unique=False,
    )
    op.create_index(
        "ix_nc_leave_allocation_day_cycle",
        "nc_leave_allocation",
        ["leave_request_day_id", "reservation_cycle"],
        unique=False,
    )

    op.create_table(
        "nc_leave_request_action",
        sa.Column(
            "leave_request_action_id", sa.UUID(), primary_key=True, nullable=False
        ),
        sa.Column("leave_request_code", sa.UUID(), nullable=False),
        sa.Column("action_type", sa.String(length=30), nullable=False),
        sa.Column("actor_user_id", sa.UUID(), nullable=False),
        sa.Column("actor_kind", sa.String(length=20), nullable=False),
        sa.Column("comment", sa.String(length=500), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action_type IN ('submit', 'approve', 'reject', 'hr_reverse')",
            name="ck_nc_leave_request_action_type",
        ),
        sa.CheckConstraint(
            "actor_kind IN ('employee', 'manager', 'hr')",
            name="ck_nc_leave_request_action_actor",
        ),
        sa.CheckConstraint(
            "action_type NOT IN ('reject', 'hr_reverse') "
            "OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="ck_nc_leave_request_action_reason",
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_code"],
            ["nc_leave_request.leave_request_code"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
    )
    op.create_index(
        "ix_nc_leave_request_action_request",
        "nc_leave_request_action",
        ["leave_request_code", "created_at"],
        unique=False,
    )

    op.create_table(
        "nc_leave_cancellation",
        sa.Column(
            "leave_cancellation_id", sa.UUID(), primary_key=True, nullable=False
        ),
        sa.Column("leave_request_code", sa.UUID(), nullable=False),
        sa.Column("requested_by_user_id", sa.UUID(), nullable=False),
        sa.Column("actor_kind", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("is_after_start", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_kind IN ('employee', 'hr')",
            name="ck_nc_leave_cancellation_actor",
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_code"],
            ["nc_leave_request.leave_request_code"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
    )
    op.create_index(
        "ix_nc_leave_cancellation_request",
        "nc_leave_cancellation",
        ["leave_request_code", "created_at"],
        unique=False,
    )

    op.create_table(
        "nc_leave_cancellation_day",
        sa.Column(
            "leave_cancellation_day_id", sa.UUID(), primary_key=True, nullable=False
        ),
        sa.Column("leave_cancellation_id", sa.UUID(), nullable=False),
        sa.Column("leave_request_day_id", sa.UUID(), nullable=False),
        sa.Column(
            "quantity",
            sa.Numeric(8, 4),
            server_default=sa.text("0.5000"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity = 0.5000",
            name="ck_nc_leave_cancellation_day_quantity",
        ),
        sa.ForeignKeyConstraint(
            ["leave_cancellation_id"],
            ["nc_leave_cancellation.leave_cancellation_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_day_id"],
            ["nc_leave_request_day.leave_request_day_id"],
            ondelete=_NO_ACTION,
        ),
        sa.UniqueConstraint(
            "leave_request_day_id",
            name="uq_nc_leave_cancellation_day_once",
        ),
    )

    op.create_table(
        "nc_leave_transaction",
        sa.Column("leave_transaction_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_type_id", sa.UUID(), nullable=False),
        sa.Column("type_code", sa.String(length=10), nullable=False),
        sa.Column("leave_year", sa.Integer(), nullable=False),
        sa.Column("leave_balance_bucket_id", sa.UUID(), nullable=False),
        sa.Column("leave_allocation_id", sa.UUID(), nullable=True),
        sa.Column("leave_request_action_id", sa.UUID(), nullable=True),
        sa.Column("leave_request_code", sa.UUID(), nullable=True),
        sa.Column("leave_request_day_id", sa.UUID(), nullable=True),
        sa.Column("leave_cancellation_id", sa.UUID(), nullable=True),
        sa.Column("leave_cancellation_day_id", sa.UUID(), nullable=True),
        sa.Column("reverses_transaction_id", sa.UUID(), nullable=True),
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("actor_kind", sa.String(length=20), nullable=False),
        sa.Column("entry_type", sa.String(length=40), nullable=False),
        sa.Column(
            "credited_delta",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "reserved_delta",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "used_delta",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "expired_delta",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "transferred_delta",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "written_off_delta",
            sa.Numeric(8, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("idempotency_key", sa.String(length=150), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type_code IN ('CL', 'SL', 'EL')",
            name="ck_nc_leave_transaction_type_code",
        ),
        sa.CheckConstraint(
            "actor_kind IN ('system', 'employee', 'manager', 'hr')",
            name="ck_nc_leave_transaction_actor_kind",
        ),
        sa.CheckConstraint(
            "(actor_kind = 'system' AND actor_user_id IS NULL) "
            "OR (actor_kind <> 'system' AND actor_user_id IS NOT NULL)",
            name="ck_nc_leave_transaction_actor",
        ),
        sa.CheckConstraint(
            "entry_type IN ('upfront_credit', 'monthly_accrual', 'carry_forward_in', "
            "'carry_forward_out', 'reservation', 'reservation_release', 'usage', "
            "'restoration', 'expiry', 'hr_adjustment', 'reversal')",
            name="ck_nc_leave_transaction_entry_type",
        ),
        sa.CheckConstraint(
            "credited_delta <> 0 OR reserved_delta <> 0 OR used_delta <> 0 "
            "OR expired_delta <> 0 OR transferred_delta <> 0 "
            "OR written_off_delta <> 0",
            name="ck_nc_leave_transaction_delta",
        ),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_type_id"], ["nc_leave_type.leave_type_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_balance_bucket_id"],
            ["nc_leave_balance_bucket.leave_balance_bucket_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_allocation_id"],
            ["nc_leave_allocation.leave_allocation_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_action_id"],
            ["nc_leave_request_action.leave_request_action_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_code"],
            ["nc_leave_request.leave_request_code"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_day_id"],
            ["nc_leave_request_day.leave_request_day_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_cancellation_id"],
            ["nc_leave_cancellation.leave_cancellation_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_cancellation_day_id"],
            ["nc_leave_cancellation_day.leave_cancellation_day_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["reverses_transaction_id"],
            ["nc_leave_transaction.leave_transaction_id"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_nc_leave_transaction_idempotency"
        ),
    )
    op.create_index(
        "ix_nc_leave_transaction_owner",
        "nc_leave_transaction",
        ["job_code", "type_code", "leave_year", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_nc_leave_transaction_request",
        "nc_leave_transaction",
        ["leave_request_code"],
        unique=False,
    )
    op.create_index(
        "ix_nc_leave_transaction_bucket",
        "nc_leave_transaction",
        ["leave_balance_bucket_id"],
        unique=False,
    )

    op.create_table(
        "nc_leave_outbox",
        sa.Column("outbox_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("idempotency_key", sa.String(length=150), nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=True),
        sa.Column("leave_request_code", sa.UUID(), nullable=True),
        sa.Column("leave_cancellation_id", sa.UUID(), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("email_status", sa.String(length=20), nullable=True),
        sa.Column(
            "email_attempt_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_type IN ('leave_submitted', 'leave_approved', 'leave_rejected', "
            "'leave_cancelled', 'leave_hr_override', 'leave_accrued', "
            "'leave_expiry_upcoming', 'leave_approval_reminder')",
            name="ck_nc_leave_outbox_event_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'processed', 'failed')",
            name="ck_nc_leave_outbox_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_nc_leave_outbox_attempt_count",
        ),
        sa.CheckConstraint(
            "email_status IS NULL OR email_status IN "
            "('pending', 'sent', 'skipped', 'failed')",
            name="ck_nc_leave_outbox_email_status",
        ),
        sa.CheckConstraint(
            "email_attempt_count >= 0",
            name="ck_nc_leave_outbox_email_attempts",
        ),
        sa.ForeignKeyConstraint(
            ["job_code"], ["nc_employee_details.job_code"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_code"],
            ["nc_leave_request.leave_request_code"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_cancellation_id"],
            ["nc_leave_cancellation.leave_cancellation_id"],
            ondelete=_NO_ACTION,
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_nc_leave_outbox_idempotency"),
    )
    op.create_index(
        "ix_nc_leave_outbox_pending",
        "nc_leave_outbox",
        ["status", "next_retry_at", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_nc_leave_outbox_job_code",
        "nc_leave_outbox",
        ["job_code"],
        unique=False,
    )

    op.create_table(
        "nc_notification",
        sa.Column("notification_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column("outbox_id", sa.UUID(), nullable=False),
        sa.Column("recipient_user_id", sa.UUID(), nullable=False),
        sa.Column("notification_type", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=150), nullable=False),
        sa.Column("body", sa.String(length=1000), nullable=False),
        sa.Column("leave_request_code", sa.UUID(), nullable=True),
        sa.Column("leave_cancellation_id", sa.UUID(), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "notification_type IN ('leave_submitted', 'leave_approved', 'leave_rejected', "
            "'leave_cancelled', 'leave_hr_override', 'leave_accrued', "
            "'leave_expiry_upcoming', 'leave_approval_reminder')",
            name="ck_nc_notification_type",
        ),
        sa.ForeignKeyConstraint(
            ["outbox_id"], ["nc_leave_outbox.outbox_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["recipient_user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
        sa.ForeignKeyConstraint(
            ["leave_request_code"],
            ["nc_leave_request.leave_request_code"],
            ondelete=_NO_ACTION,
        ),
        sa.ForeignKeyConstraint(
            ["leave_cancellation_id"],
            ["nc_leave_cancellation.leave_cancellation_id"],
            ondelete=_NO_ACTION,
        ),
        sa.UniqueConstraint(
            "outbox_id",
            "recipient_user_id",
            name="uq_nc_notification_outbox_recipient",
        ),
    )
    op.create_index(
        "ix_nc_notification_recipient_unread",
        "nc_notification",
        ["recipient_user_id", "read_at", "created_at"],
        unique=False,
    )

    op.create_table(
        "nc_leave_hr_reviewer",
        sa.Column("user_id", sa.UUID(), primary_key=True, nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["nc_user.user_id"], ondelete=_NO_ACTION),
        sa.ForeignKeyConstraint(
            ["created_by"], ["nc_user.user_id"], ondelete=_NO_ACTION
        ),
    )

    op.execute(
        sa.text(
            """
            WITH opened AS (
                INSERT INTO nc_leave_policy (
                    leave_policy_id,
                    version_number,
                    effective_from,
                    effective_to,
                    leave_year_start_month,
                    leave_year_start_day,
                    saturday_is_weekend,
                    sunday_is_weekend,
                    retroactive_window_days,
                    expiry_notice_lead_days,
                    approval_reminder_after_days,
                    outbox_max_attempts,
                    outbox_backoff_seconds,
                    created_by
                ) VALUES (
                    gen_random_uuid(),
                    1,
                    DATE '2026-01-01',
                    NULL,
                    1,
                    1,
                    TRUE,
                    TRUE,
                    7,
                    NULL,
                    NULL,
                    NULL,
                    NULL,
                    NULL
                )
                RETURNING leave_policy_id
            )
            INSERT INTO nc_leave_type (
                leave_type_id,
                leave_policy_id,
                type_code,
                display_name,
                annual_entitlement,
                credit_method,
                prorate_for_new_joiner,
                credit_timing,
                allow_carry_forward,
                carry_forward_cap,
                expires_at_leave_year_end,
                is_paid,
                sort_order
            )
            SELECT
                gen_random_uuid(),
                opened.leave_policy_id,
                spec.type_code,
                spec.display_name,
                spec.annual_entitlement,
                spec.credit_method,
                TRUE,
                spec.credit_timing,
                spec.allow_carry_forward,
                spec.carry_forward_cap,
                TRUE,
                TRUE,
                spec.sort_order
            FROM opened
            JOIN (
                SELECT
                    'CL'::varchar(10) AS type_code,
                    'Casual Leave'::varchar(50) AS display_name,
                    7.0000::numeric(8, 4) AS annual_entitlement,
                    'upfront'::varchar(20) AS credit_method,
                    'year_start'::varchar(20) AS credit_timing,
                    FALSE AS allow_carry_forward,
                    NULL::numeric(8, 4) AS carry_forward_cap,
                    1::smallint AS sort_order
                UNION ALL
                SELECT
                    'SL', 'Sick Leave', 7.0000, 'upfront',
                    'year_start', FALSE, NULL, 2
                UNION ALL
                SELECT
                    'EL', 'Earned Leave', 16.0000, 'monthly',
                    'month_end', TRUE, 30.0000, 3
            ) AS spec ON TRUE
            """
        )
    )


def downgrade() -> None:
    """Drop the new leave rows and restore the empty legacy tables."""
    op.drop_table("nc_notification")
    op.drop_table("nc_leave_outbox")
    op.drop_table("nc_leave_hr_reviewer")
    op.drop_table("nc_leave_transaction")
    op.drop_table("nc_leave_cancellation_day")
    op.drop_table("nc_leave_cancellation")
    op.drop_table("nc_leave_request_action")
    op.drop_table("nc_leave_allocation")
    op.drop_table("nc_leave_request_day")
    op.drop_table("nc_leave_request")
    op.drop_table("nc_leave_balance_bucket")
    op.drop_table("nc_leave_balance")
    op.drop_table("nc_company_holiday")
    op.drop_table("nc_leave_type")
    op.drop_table("nc_leave_policy")

    op.drop_constraint(
        "ck_nc_employee_details_employment_dates",
        "nc_employee_details",
        type_="check",
    )
    op.drop_index(
        "ix_nc_employee_details_reporting_manager_user_id",
        table_name="nc_employee_details",
    )
    op.drop_constraint(
        "nc_employee_details_reporting_manager_user_id_fkey",
        "nc_employee_details",
        type_="foreignkey",
    )
    op.drop_column("nc_employee_details", "last_working_date")
    op.drop_column("nc_employee_details", "date_of_joining")
    op.drop_column("nc_employee_details", "reporting_manager_user_id")

    op.create_table(
        "nc_leave_balance",
        sa.Column("leave_balance_code", sa.UUID(), nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_type", sa.String(length=50), nullable=True),
        sa.Column("leave_per_year", sa.Integer(), nullable=True),
        sa.Column("carry_forward", sa.Integer(), nullable=True),
        sa.Column("leave_used", sa.Integer(), nullable=True),
        sa.Column("status", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column("update_datetime", sa.DateTime(timezone=True), nullable=True),
        sa.Column("f1", sa.Integer(), nullable=True),
        sa.Column("f2", sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(["job_code"], ["nc_user.user_id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["nc_user.user_id"]),
        sa.PrimaryKeyConstraint("leave_balance_code"),
    )
    op.create_table(
        "nc_leave_request",
        sa.Column("leave_request_code", sa.UUID(), nullable=False),
        sa.Column("job_code", sa.UUID(), nullable=False),
        sa.Column("leave_type", sa.String(length=50), nullable=True),
        sa.Column("leave_count", sa.Integer(), nullable=True),
        sa.Column("approvedBy", sa.UUID(), nullable=True),
        sa.Column("leave_comment", sa.String(length=50), nullable=True),
        sa.Column("status", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column("update_datetime", sa.DateTime(timezone=True), nullable=True),
        sa.Column("f1", sa.Integer(), nullable=True),
        sa.Column("f2", sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(["approvedBy"], ["nc_user.user_id"]),
        sa.ForeignKeyConstraint(["job_code"], ["nc_employee_details.job_code"]),
        sa.ForeignKeyConstraint(["updated_by"], ["nc_user.user_id"]),
        sa.PrimaryKeyConstraint("leave_request_code"),
    )
