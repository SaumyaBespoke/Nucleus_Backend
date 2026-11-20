"""Add effective-dated employee compensation inputs.

Revision ID: 20261106_04
Revises: 20261106_03
Create Date: 2026-11-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261106_04"
down_revision: Union[str, Sequence[str], None] = "20261106_03"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("nc_compensation_details")}

    additions = (
        ("effective_from", sa.Column("effective_from", sa.Date(), nullable=True)),
        ("effective_to", sa.Column("effective_to", sa.Date(), nullable=True)),
        ("annual_ctc", sa.Column("annual_ctc", sa.Numeric(14, 2), nullable=True)),
        (
            "currency_code",
            sa.Column(
                "currency_code",
                sa.String(length=3),
                nullable=False,
                server_default=sa.text("'INR'"),
            ),
        ),
        ("pf_applicable", sa.Column("pf_applicable", sa.Boolean(), nullable=True)),
        ("professional_tax_state", sa.Column("professional_tax_state", sa.String(length=50), nullable=True)),
        ("salary_revision_reason", sa.Column("salary_revision_reason", sa.String(length=500), nullable=True)),
    )
    for column_name, column in additions:
        if column_name not in columns:
            op.add_column("nc_compensation_details", column)

    inspector.clear_cache()
    duplicates = bind.execute(
        sa.text(
            """
            SELECT job_code::text AS job_code,
                   effective_from::text AS effective_from,
                   COUNT(*) AS duplicate_count
            FROM nc_compensation_details
            WHERE effective_from IS NOT NULL
            GROUP BY job_code, effective_from
            HAVING COUNT(*) > 1
            ORDER BY job_code, effective_from
            """
        )
    ).fetchall()
    if duplicates:
        detail = "; ".join(
            f"job_code={row.job_code} effective_from={row.effective_from} count={row.duplicate_count}"
            for row in duplicates
        )
        raise RuntimeError(
            "Refusing to add uq_compensation_job_effective_from because "
            "duplicate compensation versions already exist. No compensation "
            f"rows were changed. {detail}"
        )

    constraints = {constraint["name"] for constraint in inspector.get_check_constraints("nc_compensation_details")}
    if "ck_compensation_effective_dates" not in constraints:
        op.create_check_constraint(
            "ck_compensation_effective_dates",
            "nc_compensation_details",
            "effective_to IS NULL OR effective_from IS NULL OR effective_to >= effective_from",
        )

    unique_constraints = {
        constraint["name"] for constraint in inspector.get_unique_constraints("nc_compensation_details")
    }
    if "uq_compensation_job_effective_from" not in unique_constraints:
        op.create_unique_constraint(
            "uq_compensation_job_effective_from",
            "nc_compensation_details",
            ["job_code", "effective_from"],
        )

    indexes = {index["name"] for index in inspector.get_indexes("nc_compensation_details")}
    if "ix_nc_compensation_details_effective_from" not in indexes:
        op.create_index(
            "ix_nc_compensation_details_effective_from",
            "nc_compensation_details",
            ["effective_from"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    indexes = {index["name"] for index in inspector.get_indexes("nc_compensation_details")}
    if "ix_nc_compensation_details_effective_from" in indexes:
        op.drop_index("ix_nc_compensation_details_effective_from", table_name="nc_compensation_details")

    constraints = {constraint["name"] for constraint in inspector.get_check_constraints("nc_compensation_details")}
    if "ck_compensation_effective_dates" in constraints:
        op.drop_constraint("ck_compensation_effective_dates", "nc_compensation_details", type_="check")

    unique_constraints = {
        constraint["name"] for constraint in inspector.get_unique_constraints("nc_compensation_details")
    }
    if "uq_compensation_job_effective_from" in unique_constraints:
        op.drop_constraint("uq_compensation_job_effective_from", "nc_compensation_details", type_="unique")

    columns = {column["name"] for column in inspector.get_columns("nc_compensation_details")}
    for column_name in (
        "salary_revision_reason",
        "professional_tax_state",
        "pf_applicable",
        "currency_code",
        "annual_ctc",
        "effective_to",
        "effective_from",
    ):
        if column_name in columns:
            op.drop_column("nc_compensation_details", column_name)
