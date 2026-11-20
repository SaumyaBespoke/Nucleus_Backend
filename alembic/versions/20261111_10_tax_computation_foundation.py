"""Add versioned annual income-tax computation records.

Revision ID: 20261111_10
Revises: 20261106_09
Create Date: 2026-11-11
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261111_10"
down_revision = "20261106_09"
branch_labels = None
depends_on = None


def _ensure_index(inspector, table_name: str, index_name: str, columns: list[str], **kwargs) -> None:
    if not inspector.has_table(table_name):
        return
    names = {item["name"] for item in inspector.get_indexes(table_name)}
    if index_name not in names:
        op.create_index(index_name, table_name, columns, **kwargs)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())
    if "nc_tax_policy_version" not in existing_tables:
        op.create_table(
        "nc_tax_policy_version",
        sa.Column("tax_policy_code", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("country_code", sa.String(2), nullable=False, server_default="IN"),
        sa.Column("jurisdiction_code", sa.String(50), nullable=False, server_default="national"), sa.Column("tax_year", sa.String(7), nullable=False),
        sa.Column("tax_regime", sa.String(10), nullable=False), sa.Column("version", sa.String(30), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False), sa.Column("effective_to", sa.Date()),
        sa.Column("rules", sa.JSON(), nullable=False), sa.Column("lifecycle_status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("approved_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id")), sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("country_code", "jurisdiction_code", "tax_year", "tax_regime", "version", name="uq_tax_policy_scope_version"),
        sa.CheckConstraint("tax_regime IN ('new', 'old')", name="ck_tax_policy_regime"), sa.CheckConstraint("lifecycle_status IN ('draft', 'active', 'retired')", name="ck_tax_policy_status"),
        )
        op.create_index("ix_tax_policy_year", "nc_tax_policy_version", ["tax_year"])
        op.create_index(
            "uq_active_tax_policy_scope",
            "nc_tax_policy_version",
            ["country_code", "jurisdiction_code", "tax_year", "tax_regime"],
            unique=True,
            postgresql_where=sa.text("lifecycle_status = 'active'"),
        )
    if "nc_employee_tax_profile" not in existing_tables:
        op.create_table(
        "nc_employee_tax_profile",
        sa.Column("tax_profile_code", postgresql.UUID(as_uuid=True), primary_key=True), sa.Column("employee_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False),
        sa.Column("tax_year", sa.String(7), nullable=False), sa.Column("tax_regime", sa.String(10), nullable=False, server_default="new"), sa.Column("residency_status", sa.String(30), nullable=False, server_default="resident"),
        sa.Column("employment_start_date", sa.Date()), sa.Column("employment_end_date", sa.Date()),
        sa.Column("other_income", sa.Numeric(14, 2), nullable=False, server_default="0"), sa.Column("previous_employer_taxable_income", sa.Numeric(14, 2), nullable=False, server_default="0"), sa.Column("previous_employer_tds", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("declarations", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")), sa.Column("approved_declarations", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column("lifecycle_status", sa.String(20), nullable=False, server_default="draft"), sa.Column("approved_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id")), sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False), sa.Column("updated_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id")), sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("employee_user_id", "tax_year", name="uq_employee_tax_profile_year"), sa.CheckConstraint("tax_regime IN ('new', 'old')", name="ck_employee_tax_profile_regime"), sa.CheckConstraint("lifecycle_status IN ('draft', 'approved')", name="ck_employee_tax_profile_status"),
    )
        op.create_index("ix_employee_tax_profile_year", "nc_employee_tax_profile", ["tax_year"])
    if "nc_annual_tax_computation" not in existing_tables:
        op.create_table(
        "nc_annual_tax_computation",
        sa.Column("tax_computation_code", postgresql.UUID(as_uuid=True), primary_key=True), sa.Column("employee_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False),
        sa.Column("tax_profile_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_employee_tax_profile.tax_profile_code"), nullable=False), sa.Column("tax_policy_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_tax_policy_version.tax_policy_code"), nullable=False),
        sa.Column("tax_year", sa.String(7), nullable=False), sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("projected_annual_income", sa.Numeric(14, 2), nullable=False), sa.Column("taxable_income", sa.Numeric(14, 2), nullable=False), sa.Column("projected_annual_tax", sa.Numeric(14, 2), nullable=False), sa.Column("tds_deducted_ytd", sa.Numeric(14, 2), nullable=False), sa.Column("remaining_tds", sa.Numeric(14, 2), nullable=False), sa.Column("recommended_monthly_tds", sa.Numeric(14, 2), nullable=False), sa.Column("calculation_snapshot", sa.JSON(), nullable=False),
        sa.Column("lifecycle_status", sa.String(20), nullable=False, server_default="draft"), sa.Column("published_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id")), sa.Column("published_at", sa.DateTime(timezone=True)), sa.Column("created_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("employee_user_id", "tax_year", "version", name="uq_annual_tax_computation_version"), sa.CheckConstraint("lifecycle_status IN ('draft', 'reviewed', 'published')", name="ck_annual_tax_computation_status"),
    )
        op.create_index("ix_annual_tax_computation_year", "nc_annual_tax_computation", ["tax_year"])

    inspector.clear_cache()
    _ensure_index(inspector, "nc_tax_policy_version", "ix_tax_policy_year", ["tax_year"])
    _ensure_index(
        inspector,
        "nc_tax_policy_version",
        "uq_active_tax_policy_scope",
        ["country_code", "jurisdiction_code", "tax_year", "tax_regime"],
        unique=True,
        postgresql_where=sa.text("lifecycle_status = 'active'"),
    )
    _ensure_index(inspector, "nc_employee_tax_profile", "ix_employee_tax_profile_year", ["tax_year"])
    _ensure_index(inspector, "nc_annual_tax_computation", "ix_annual_tax_computation_year", ["tax_year"])
    _ensure_index(
        inspector,
        "nc_employee_tax_profile",
        "ix_nc_employee_tax_profile_employee_user_id",
        ["employee_user_id"],
    )
    _ensure_index(
        inspector,
        "nc_annual_tax_computation",
        "ix_nc_annual_tax_computation_employee_user_id",
        ["employee_user_id"],
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing_tables = set(inspector.get_table_names())
    for table_name in (
        "nc_annual_tax_computation",
        "nc_employee_tax_profile",
        "nc_tax_policy_version",
    ):
        if table_name in existing_tables:
            op.drop_table(table_name)
