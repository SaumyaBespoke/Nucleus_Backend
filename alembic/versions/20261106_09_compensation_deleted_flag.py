"""Repair missing legacy compensation soft-delete flag.

Revision ID: 20261106_09
Revises: 20261106_08
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_09"
down_revision: Union[str, Sequence[str], None] = "20261106_08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"]: column for column in inspector.get_columns("nc_compensation_details")}
    if "deleted" not in columns:
        op.add_column(
            "nc_compensation_details",
            sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )
    else:
        op.execute(sa.text("UPDATE nc_compensation_details SET deleted = false WHERE deleted IS NULL"))
        if columns["deleted"]["nullable"]:
            op.alter_column(
                "nc_compensation_details",
                "deleted",
                existing_type=sa.Boolean(),
                nullable=False,
                server_default=sa.text("false"),
            )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"]: column for column in inspector.get_columns("nc_compensation_details")}
    deleted = columns.get("deleted")
    if deleted is None or deleted["nullable"]:
        return
    # deleted belongs to the pre-payroll compensation table. Restore the
    # previous nullability without dropping stored soft-delete values.
    op.alter_column(
        "nc_compensation_details",
        "deleted",
        existing_type=sa.Boolean(),
        nullable=True,
        server_default=None,
    )
