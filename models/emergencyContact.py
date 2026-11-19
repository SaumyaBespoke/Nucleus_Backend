from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, Sequence, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_EmergencyContact(Base):
    __tablename__ = "nc_emergency_contact"
    __table_args__ = (
        Index(
            "uq_emergency_primary",
            "job_code",
            unique=True,
            postgresql_where=text("is_primary IS TRUE AND deleted IS NOT TRUE"),
        ),
    )

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tcode = Column(
        Integer,
        Sequence("emergency_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    employee_code = Column(Integer, ForeignKey("nc_employee_details.employee_code"), nullable=False)
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code"), nullable=False)

    contact_name = Column(String(100), nullable=False)
    relationship = Column(String(50), nullable=False)
    phone = Column(String(20), nullable=False)
    is_primary = Column(Boolean, nullable=False, default=False, server_default="false")

    deleted = Column(Boolean, nullable=False, default=False, server_default="false")
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
