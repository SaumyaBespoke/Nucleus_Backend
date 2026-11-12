from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, Sequence, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_BankDetails(Base):
    __tablename__ = "nc_bank_details"
    __table_args__ = (
        Index(
            "uq_bank_active_job",
            "job_code",
            unique=True,
            postgresql_where=text("deleted IS NOT TRUE"),
        ),
    )

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tcode = Column(
        Integer,
        Sequence("bank_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    employee_code = Column(Integer, ForeignKey("nc_employee_details.employee_code"), nullable=False)
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code"), nullable=False)

    bankName = Column(String(100))
    accountNumber = Column(String(512))
    ifsc = Column(String(11))
    branch_name = Column(String(100))
    account_type = Column(String(20))
    account_holder_name = Column(String(100))
    # Legacy columns. New writes go to nc_identification. Reads fall back here.
    uan_number = Column(String(12))
    pan_number = Column(String(10))

    deleted = Column(Boolean, nullable=False, default=False, server_default="false")
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
