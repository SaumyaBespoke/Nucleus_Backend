"""allow a reporting manager to cancel a direct report's leave

Revision ID: 20261130_25
Revises: f9a261174fcb
Create Date: 2026-11-30
"""

from typing import Sequence, Union

from alembic import op


revision: str = "20261130_25"
down_revision: Union[str, Sequence[str], None] = "f9a261174fcb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "nc_leave_cancellation"
_NAME = "ck_nc_leave_cancellation_actor"


def upgrade() -> None:
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(_NAME, _TABLE, "actor_kind IN ('employee', 'manager', 'hr')")


def downgrade() -> None:
    # Fails if manager cancellations exist; remove or reassign them first.
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(_NAME, _TABLE, "actor_kind IN ('employee', 'hr')")
