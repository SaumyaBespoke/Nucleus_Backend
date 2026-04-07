from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid
from datetime import date




# -------------------Family details----------------------






class nc_FamilyDetails(Base):
    __tablename__ = "nc_family_details"

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)

    tcode = Column(
        Integer,
        Sequence("family_code_seq", start=1, increment=1),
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

    full_name = Column(String(50))
    relation_type = Column(String(50))
    dob = Column(DateTime(timezone=True))
    gender = Column(String(10))
    dependent = Column(Boolean, default=False)

    deleted = Column(Boolean, default=False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))

    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))




