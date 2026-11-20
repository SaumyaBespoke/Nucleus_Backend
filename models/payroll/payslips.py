from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Integer, JSON, Numeric, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid
from datetime import date


# # ---------------------------Payslip-------------

class nc_payslip(Base):
    __tablename__ = "nc_payslip"
    __table_args__ = (
        CheckConstraint(
            "lifecycle_status IN ('draft', 'reviewed', 'rejected', 'published')",
            name="ck_payslip_lifecycle_status",
        ),
        CheckConstraint(
            "payslip_storage_provider IS NULL OR "
            "payslip_storage_provider IN ('local', 'google_drive')",
            name="ck_payslip_storage_provider",
        ),
        CheckConstraint(
            "("
            "payslip_storage_provider IS NULL "
            "AND (payslip_drive_file_id IS NULL OR payslip_drive_file_id = '') "
            ") OR ("
            "payslip_storage_provider = 'local' "
            "AND payslip_file_path IS NOT NULL "
            "AND payslip_file_path <> '' "
            "AND payslip_file_path NOT LIKE 'gdrive:%' "
            "AND (payslip_drive_file_id IS NULL OR payslip_drive_file_id = '') "
            ") OR ("
            "payslip_storage_provider = 'google_drive' "
            "AND payslip_drive_file_id IS NOT NULL "
            "AND payslip_drive_file_id <> '' "
            "AND (payslip_file_path IS NULL OR payslip_file_path = '') "
            ")",
            name="ck_payslip_storage_locator",
        ),
    )

    # Legacy name: this column stores nc_user.user_id, not an employee job code.
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    payslip_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    payslip_name = Column(String(100))
    # Local relative/absolute path. After migration 20261121_22, Drive files use
    # payslip_drive_file_id instead. Transitional ``gdrive:<file_id>`` values may
    # still appear until that migration is applied.
    payslip_file_path = Column(String(255))
    # Coordinated with alembic revision 20261121_22 — apply that migration before
    # deploying this model mapping to a live database.
    payslip_storage_provider = Column(String(20), nullable=True)
    payslip_drive_file_id = Column(String(128), nullable=True)
    # Null for legacy payslips until they are assigned to a monthly payroll run.
    payroll_run_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_payroll_run.payroll_run_code"),
        nullable=True,
        index=True,
    )
    pay_period = Column(String(7), nullable=True)  # YYYY-MM
    # Final monthly snapshot used to render this exact payslip, not current employee data.
    compensation_code = Column(UUID(as_uuid=True), ForeignKey("nc_compensation_details.tid"), nullable=True)
    period_start = Column(Date, nullable=True)
    period_end = Column(Date, nullable=True)
    payment_date = Column(Date, nullable=True)
    paid_days = Column(Numeric(5, 2), nullable=True)
    lop_days = Column(Numeric(5, 2), nullable=True)
    gross_earnings = Column(Numeric(14, 2), nullable=True)
    total_deductions = Column(Numeric(14, 2), nullable=True)
    net_pay = Column(Numeric(14, 2), nullable=True)
    employee_snapshot = Column(JSON, nullable=True)
    calculation_snapshot = Column(JSON, nullable=True)
    lifecycle_status = Column(String(20), nullable=False, default="draft")
    version = Column(Integer, nullable=False, default=1)
    correction_reason = Column(String(500), nullable=True)
    supersedes_payslip_code = Column(UUID(as_uuid=True), ForeignKey("nc_payslip.payslip_code"), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_at = Column(DateTime(timezone=True))
    reviewed_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    rejection_reason = Column(String(500), nullable=True)
    rejected_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    rejected_at = Column(DateTime(timezone=True), nullable=True)
    published_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
