"""Earned-leave policy effective 1 September 2026: accrual decisions, encashment tracking.

Schema (additive):
* ``nc_leave_transaction``: new entry type ``encashment`` (days leave the balance through
  ``written_off_delta`` when an HR Admin marks pending encashment as encashed).
* ``nc_leave_accrual_assessment``: one row per employee and month decided under the new
  rules (credited, or nothing at the 60-day maximum), with the pro-rata inputs.
* ``nc_leave_encashment``: immutable history of HR Admin encashment marks.

Data (policy rows only; no balance, bucket or ledger row is touched):
* EL leave types that carry forward stop expiring at year end
  (``expires_at_leave_year_end = false``): the policy has no expiry or forfeiture, and
  year-end now carries the whole EL balance forward.
* The open leave policy's ``approval_reminder_after_days`` is set to 2 where it is empty
  (HR can still change it through the existing policy update).

Downgrade refuses while any encashment, accrual decision or encashment ledger row exists,
and does not restore the expiry flag or reminder interval (re-set them through the policy
endpoints if needed).
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261210_33"
down_revision = "20261209_32"
branch_labels = None
depends_on = None

_OLD_TYPES = (
    "upfront_credit", "monthly_accrual", "carry_forward_in", "carry_forward_out", "reservation",
    "reservation_release", "usage", "restoration", "expiry", "hr_adjustment", "reversal",
)
_NEW_TYPES = _OLD_TYPES + ("encashment",)


def _entry_type_check(types: tuple[str, ...]) -> str:
    return "entry_type IN (" + ", ".join(f"'{name}'" for name in types) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_nc_leave_transaction_entry_type", "nc_leave_transaction", type_="check")
    op.create_check_constraint(
        "ck_nc_leave_transaction_entry_type", "nc_leave_transaction", _entry_type_check(_NEW_TYPES)
    )

    op.create_table(
        "nc_leave_accrual_assessment",
        sa.Column("leave_accrual_assessment_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_code", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("nc_employee_details.job_code", ondelete="NO ACTION"), nullable=False),
        sa.Column("type_code", sa.String(10), nullable=False),
        sa.Column("leave_year", sa.Integer(), nullable=False),
        sa.Column("accrual_period", sa.Date(), nullable=False),
        sa.Column("employed_days", sa.Integer(), nullable=False),
        sa.Column("days_in_month", sa.Integer(), nullable=False),
        sa.Column("prorated_quantity", sa.Numeric(8, 4), nullable=False),
        sa.Column("position_before", sa.Numeric(8, 4), nullable=False),
        sa.Column("maximum_balance", sa.Numeric(8, 4), nullable=False),
        sa.Column("credited_quantity", sa.Numeric(8, 4), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("leave_balance_bucket_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("nc_leave_balance_bucket.leave_balance_bucket_id", ondelete="NO ACTION")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("type_code = 'EL'", name="ck_nc_leave_accrual_assessment_type"),
        sa.CheckConstraint("status IN ('credited', 'at_maximum')", name="ck_nc_leave_accrual_assessment_status"),
        sa.CheckConstraint(
            "days_in_month BETWEEN 28 AND 31 AND employed_days BETWEEN 1 AND days_in_month",
            name="ck_nc_leave_accrual_assessment_days",
        ),
        sa.CheckConstraint(
            "prorated_quantity > 0 AND credited_quantity >= 0 "
            "AND credited_quantity <= prorated_quantity AND maximum_balance > 0",
            name="ck_nc_leave_accrual_assessment_quantities",
        ),
        sa.CheckConstraint(
            "(status = 'credited' AND credited_quantity > 0 AND leave_balance_bucket_id IS NOT NULL) "
            "OR (status = 'at_maximum' AND credited_quantity = 0 AND leave_balance_bucket_id IS NULL)",
            name="ck_nc_leave_accrual_assessment_outcome",
        ),
        sa.UniqueConstraint("job_code", "type_code", "accrual_period",
                            name="uq_nc_leave_accrual_assessment_period"),
    )

    op.create_table(
        "nc_leave_encashment",
        sa.Column("leave_encashment_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("job_code", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("nc_employee_details.job_code", ondelete="NO ACTION"), nullable=False),
        sa.Column("type_code", sa.String(10), nullable=False),
        sa.Column("quantity", sa.Numeric(8, 4), nullable=False),
        sa.Column("position_before", sa.Numeric(8, 4), nullable=False),
        sa.Column("pending_before", sa.Numeric(8, 4), nullable=False),
        sa.Column("position_after", sa.Numeric(8, 4), nullable=False),
        sa.Column("pending_after", sa.Numeric(8, 4), nullable=False),
        sa.Column("maximum_balance", sa.Numeric(8, 4), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("nc_user.user_id", ondelete="NO ACTION"), nullable=False),
        sa.Column("request_key", sa.String(150), nullable=False),
        sa.Column("note", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("type_code = 'EL'", name="ck_nc_leave_encashment_type"),
        sa.CheckConstraint("quantity > 0 AND quantity <= pending_before AND maximum_balance > 0",
                           name="ck_nc_leave_encashment_quantity"),
        sa.CheckConstraint(
            "position_after = position_before - quantity "
            "AND pending_after = pending_before - quantity AND pending_after >= 0",
            name="ck_nc_leave_encashment_arithmetic",
        ),
        sa.UniqueConstraint("request_key", name="uq_nc_leave_encashment_request_key"),
    )
    op.create_index("ix_nc_leave_encashment_job_code", "nc_leave_encashment", ["job_code", "created_at"])

    op.execute(
        "UPDATE nc_leave_type SET expires_at_leave_year_end = false "
        "WHERE type_code = 'EL' AND allow_carry_forward = true AND expires_at_leave_year_end = true"
    )
    op.execute(
        "UPDATE nc_leave_policy SET approval_reminder_after_days = 2 "
        "WHERE effective_to IS NULL AND approval_reminder_after_days IS NULL"
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM nc_leave_encashment)
             OR EXISTS (SELECT 1 FROM nc_leave_accrual_assessment)
             OR EXISTS (SELECT 1 FROM nc_leave_transaction WHERE entry_type = 'encashment') THEN
            RAISE EXCEPTION 'refusing downgrade: encashment or accrual decisions exist';
          END IF;
        END $$;
        """
    )
    op.drop_index("ix_nc_leave_encashment_job_code", table_name="nc_leave_encashment")
    op.drop_table("nc_leave_encashment")
    op.drop_table("nc_leave_accrual_assessment")
    op.drop_constraint("ck_nc_leave_transaction_entry_type", "nc_leave_transaction", type_="check")
    op.create_check_constraint(
        "ck_nc_leave_transaction_entry_type", "nc_leave_transaction", _entry_type_check(_OLD_TYPES)
    )
