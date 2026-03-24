from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid
from datetime import date


# # ---------------------------Contact information-------------

class nc_ContactDetails(Base):
    __tablename__ = "nc_contact_details"

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    tcode = Column(
        Integer,
        Sequence("user_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True
    )

    employee_code = Column(
        Integer,
        ForeignKey("nc_employee_details.employee_code"),
        nullable=False
    )

    job_code = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_employee_details.job_code"),
        nullable=False
    )

    personal_email = Column(String(50))
    mobile_number = Column(String(14))
    alternate_contact_number = Column(String(14))

    # Current Address
    current_address_line1 = Column(String(50))
    current_address_line2 = Column(String(50))
    current_city = Column(String(50))
    current_state = Column(String(50))
    current_country = Column(String(50))
    current_postal_code = Column(Integer)

    # Permanent Address
    permanent_address_line1 = Column(String(50))
    permanent_address_line2 = Column(String(50))
    permanent_city = Column(String(50))
    permanent_state = Column(String(50))
    permanent_country = Column(String(50))
    permanent_postal_code = Column(Integer)

    emergency_contact_name = Column(String(50))
    emergency_contact_relationship = Column(String(50))
    emergency_contact_number = Column(String(14))

    preferred_communication_language = Column(String(50))


    deleted = Column(Boolean, default = False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))

    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))



