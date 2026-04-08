from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid
from datetime import date


# # ---------------------------Payslip-------------

class nc_payslip(Base):
    __tablename__ = "nc_payslip"

    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    payslip_code = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    payslip_id = Column(Integer, Sequence("payslip_code_seq", start=1, increment=1), unique=True, nullable=False, index=True)
    payslip_name = Column(String(100))
    payslip_status = Column(Integer) #(active = 1, inactive = 2)
    payslip_month = Column(String(10))  
    payslip_year = Column(String(10))
    payslip_file_path = Column(String(255))
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_at = Column(DateTime(timezone=True))
    