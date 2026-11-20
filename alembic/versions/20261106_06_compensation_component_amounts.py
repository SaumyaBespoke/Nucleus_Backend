"""Store configured compensation component amounts as monetary values.

Revision ID: 20261106_06
Revises: 20261106_05
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_06"
down_revision: Union[str, Sequence[str], None] = "20261106_05"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COMPONENT_COLUMNS = ("bonus", "pf", "professional_tax", "tds")


def upgrade() -> None:
    """Preserve legacy values while allowing paise amounts for new payroll data."""
    bind = op.get_bind()
    columns = {column["name"]: column for column in sa.inspect(bind).get_columns("nc_compensation_details")}
    for column_name in COMPONENT_COLUMNS:
        if column_name not in columns:
            op.add_column(
                "nc_compensation_details",
                sa.Column(column_name, sa.Numeric(14, 2), nullable=True),
            )
            continue
        if isinstance(columns[column_name]["type"], sa.Numeric):
            continue
        op.alter_column(
            "nc_compensation_details",
            column_name,
            existing_type=columns[column_name]["type"],
            type_=sa.Numeric(14, 2),
            postgresql_using=f"{column_name}::numeric(14,2)",
            existing_nullable=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"]: column for column in sa.inspect(bind).get_columns("nc_compensation_details")}
    for column_name in COMPONENT_COLUMNS:
        if column_name in columns:
            op.alter_column(
                "nc_compensation_details",
                column_name,
                existing_type=columns[column_name]["type"],
                type_=sa.Integer(),
                postgresql_using=f"trunc({column_name})::integer",
                existing_nullable=True,
            )
