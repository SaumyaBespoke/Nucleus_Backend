from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, Sequence, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_ContactDetails(Base):
    __tablename__ = "nc_contact_details"
    __table_args__ = (
        Index(
            "uq_contact_active_job",
            "job_code",
            unique=True,
            postgresql_where=text("deleted IS NOT TRUE"),
        ),
    )

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tcode = Column(
        Integer,
        Sequence("contact_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    employee_code = Column(Integer, ForeignKey("nc_employee_details.employee_code"), nullable=False)
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code"), nullable=False)

    personal_email = Column(String(254))
    mobile_number = Column(String(15))
    alternate_contact_number = Column(String(20))

    current_address_line1 = Column(String(255))
    current_address_line2 = Column(String(255))
    current_city = Column(String(100))
    current_state = Column(String(100))
    current_country = Column(String(100))
    current_postal_code = Column(String(12))

    permanent_address_line1 = Column(String(255))
    permanent_address_line2 = Column(String(255))
    permanent_city = Column(String(100))
    permanent_state = Column(String(100))
    permanent_country = Column(String(100))
    permanent_postal_code = Column(String(12))

    preferred_communication_language = Column(String(50))

    deleted = Column(Boolean, default=False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
