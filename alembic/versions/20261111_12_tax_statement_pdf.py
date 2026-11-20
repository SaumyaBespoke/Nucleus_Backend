"""Store generated annual tax statement paths.

Revision ID: 20261111_12
Revises: 20261111_11
"""
from alembic import op
import sqlalchemy as sa

revision = "20261111_12"
down_revision = "20261111_11"
branch_labels = None
depends_on = None

def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("nc_annual_tax_computation")}
    if "statement_file_path" not in columns:
        op.add_column("nc_annual_tax_computation", sa.Column("statement_file_path", sa.String(255), nullable=True))

def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("nc_annual_tax_computation")}
    if "statement_file_path" in columns:
        op.drop_column("nc_annual_tax_computation", "statement_file_path")
