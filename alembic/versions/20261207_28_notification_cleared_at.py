"""notifications: recipients can clear them from the inbox (cleared_at)

Revision ID: 20261207_28
Revises: 20261202_27
Create Date: 2026-12-07
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261207_28"
down_revision: Union[str, Sequence[str], None] = "20261202_27"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("nc_notification", sa.Column("cleared_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("nc_notification", "cleared_at")
