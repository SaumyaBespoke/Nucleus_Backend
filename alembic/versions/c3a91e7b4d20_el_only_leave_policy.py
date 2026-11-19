"""earned leave only, 24 days a year

Revision ID: c3a91e7b4d20
Revises: b7e2c91a4d08
Create Date: 2026-11-19 16:40:00.000000

Version 1 stays effective on 1 January 2026. Earned leave becomes 24.0000
days, which the monthly formula credits as 2.0000 each month. Casual and
sick type rows are removed only when no balance, bucket, request, or
ledger row uses them. This revision does not delete leave history, and it
does not change the carry-forward cap, expiry flag, or joining-month rule
already stored on earned leave.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c3a91e7b4d20"
down_revision: Union[str, Sequence[str], None] = "b7e2c91a4d08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_HISTORY = """
SELECT 1 FROM nc_leave_balance WHERE type_code IN ('CL', 'SL')
UNION ALL
SELECT 1 FROM nc_leave_balance_bucket WHERE type_code IN ('CL', 'SL')
UNION ALL
SELECT 1 FROM nc_leave_request WHERE type_code IN ('CL', 'SL')
UNION ALL
SELECT 1 FROM nc_leave_transaction WHERE type_code IN ('CL', 'SL')
LIMIT 1
"""

_RESTORE_TYPES = """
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
    policy.leave_policy_id,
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
FROM nc_leave_policy AS policy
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
) AS spec ON TRUE
WHERE NOT EXISTS (
    SELECT 1
    FROM nc_leave_type AS existing
    WHERE existing.leave_policy_id = policy.leave_policy_id
      AND existing.type_code = spec.type_code
)
"""


def upgrade() -> None:
    connection = op.get_bind()
    if connection.execute(sa.text(_HISTORY)).first() is not None:
        raise RuntimeError(
            "CL or SL leave history exists. This revision does not delete "
            "balances, requests, or ledger rows."
        )
    connection.execute(sa.text("DELETE FROM nc_leave_type WHERE type_code IN ('CL', 'SL')"))
    connection.execute(
        sa.text(
            "UPDATE nc_leave_type SET annual_entitlement = 24.0000 "
            "WHERE type_code = 'EL'"
        )
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text(_RESTORE_TYPES))
    connection.execute(
        sa.text(
            "UPDATE nc_leave_type SET annual_entitlement = 16.0000 "
            "WHERE type_code = 'EL' AND annual_entitlement = 24.0000"
        )
    )
