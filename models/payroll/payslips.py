from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func, text
from database import Base
import uuid


# # ---------------------------Payslip-------------

class nc_payslip(Base):
    __tablename__ = "nc_payslip"
    __table_args__ = (
        UniqueConstraint("external_payslip_id", name="uq_nc_payslip_external_id"),
        Index(
            "uq_nc_payslip_registered_drive_file", "payslip_drive_file_id",
            unique=True, postgresql_where=text("payslip_drive_sha256 IS NOT NULL"),
        ),
        CheckConstraint(
            "lifecycle_status IN ('draft', 'reviewed', 'rejected', 'published')",
            name="ck_payslip_lifecycle_status",
        ),
        CheckConstraint(
            "payslip_storage_provider IS NULL OR "
            "payslip_storage_provider IN ('local', 'google_drive', 's3')",
            name="ck_payslip_storage_provider",
        ),
        CheckConstraint(
            "(payslip_storage_provider IS NOT DISTINCT FROM 's3' AND payslip_s3_object_key IS NOT NULL "
            "AND btrim(payslip_s3_object_key) <> '' AND payslip_file_path IS NULL AND payslip_drive_file_id IS NULL) OR ("
            "payslip_s3_object_key IS NULL AND payslip_storage_provider IS DISTINCT FROM 's3' AND (("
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
            ")))",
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
    payslip_drive_sha256 = Column(String(64), nullable=True)
    payslip_s3_object_key = Column(String(1024), nullable=True)
    payslip_s3_version_id = Column(String(1024), nullable=True)
    external_payslip_id = Column(String(100), nullable=True)
    pay_period = Column(String(7), nullable=True)  # YYYY-MM
    lifecycle_status = Column(String(20), nullable=False, default="draft")
    version = Column(Integer, nullable=False, default=1)
    supersedes_payslip_code = Column(UUID(as_uuid=True), ForeignKey("nc_payslip.payslip_code"), nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_at = Column(DateTime(timezone=True))
    published_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
