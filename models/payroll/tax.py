"""Versioned tax policy, employee tax input, and annual computation records."""

import uuid

from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer, JSON, Numeric, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base


class nc_tax_policy_version(Base):
    __tablename__ = "nc_tax_policy_version"
    __table_args__ = (
        UniqueConstraint("country_code", "jurisdiction_code", "tax_year", "tax_regime", "version", name="uq_tax_policy_scope_version"),
        Index(
            "uq_active_tax_policy_scope",
            "country_code", "jurisdiction_code", "tax_year", "tax_regime",
            unique=True,
            postgresql_where=text("lifecycle_status = 'active'"),
        ),
        CheckConstraint("tax_regime IN ('new', 'old')", name="ck_tax_policy_regime"),
        CheckConstraint("lifecycle_status IN ('draft', 'active', 'retired')", name="ck_tax_policy_status"),
    )

    tax_policy_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    country_code = Column(String(2), nullable=False, default="IN")
    # "national" is explicit so the uniqueness constraint works in PostgreSQL;
    # PostgreSQL treats multiple NULLs as distinct in a unique constraint.
    jurisdiction_code = Column(String(50), nullable=False, default="national")
    tax_year = Column(String(7), nullable=False, index=True)  # Example: 2026-27
    tax_regime = Column(String(10), nullable=False)
    version = Column(String(30), nullable=False)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date, nullable=True)
    rules = Column(JSON, nullable=False)
    lifecycle_status = Column(String(20), nullable=False, default="draft")
    approved_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class nc_employee_tax_profile(Base):
    __tablename__ = "nc_employee_tax_profile"
    __table_args__ = (
        UniqueConstraint("employee_user_id", "tax_year", name="uq_employee_tax_profile_year"),
        CheckConstraint("tax_regime IN ('new', 'old')", name="ck_employee_tax_profile_regime"),
        CheckConstraint("lifecycle_status IN ('draft', 'approved')", name="ck_employee_tax_profile_status"),
    )

    tax_profile_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    employee_user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    tax_year = Column(String(7), nullable=False, index=True)
    tax_regime = Column(String(10), nullable=False, default="new")
    residency_status = Column(String(30), nullable=False, default="resident")
    employment_start_date = Column(Date, nullable=True)
    employment_end_date = Column(Date, nullable=True)
    other_income = Column(Numeric(14, 2), nullable=False, default=0)
    previous_employer_taxable_income = Column(Numeric(14, 2), nullable=False, default=0)
    previous_employer_tds = Column(Numeric(14, 2), nullable=False, default=0)
    declarations = Column(JSON, nullable=False, default=dict)
    approved_declarations = Column(JSON, nullable=False, default=dict)
    lifecycle_status = Column(String(20), nullable=False, default="draft")
    approved_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=True)


class nc_annual_tax_computation(Base):
    __tablename__ = "nc_annual_tax_computation"
    __table_args__ = (
        UniqueConstraint("employee_user_id", "tax_year", "version", name="uq_annual_tax_computation_version"),
        CheckConstraint("lifecycle_status IN ('draft', 'reviewed', 'published')", name="ck_annual_tax_computation_status"),
    )

    tax_computation_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    employee_user_id = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False, index=True)
    tax_profile_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_tax_profile.tax_profile_code"), nullable=False)
    tax_policy_code = Column(UUID(as_uuid=True), ForeignKey("nc_tax_policy_version.tax_policy_code"), nullable=False)
    tax_year = Column(String(7), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)
    projected_annual_income = Column(Numeric(14, 2), nullable=False)
    taxable_income = Column(Numeric(14, 2), nullable=False)
    projected_annual_tax = Column(Numeric(14, 2), nullable=False)
    tds_deducted_ytd = Column(Numeric(14, 2), nullable=False)
    remaining_tds = Column(Numeric(14, 2), nullable=False)
    recommended_monthly_tds = Column(Numeric(14, 2), nullable=False)
    calculation_snapshot = Column(JSON, nullable=False)
    statement_file_path = Column(String(255), nullable=True)
    lifecycle_status = Column(String(20), nullable=False, default="draft")
    published_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
