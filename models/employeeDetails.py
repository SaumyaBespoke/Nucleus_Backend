from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid
from datetime import date




# # -------------------Personal Information------------------



class nc_EmployeeDetails(Base):
    __tablename__ = "nc_employee_details"
    # contains UUID for the job code
    job_code = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )
    # will be used in the case of Employee Code/this will be the employee code of individual.
    employee_code = Column(
        Integer,
        Sequence("user_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True
    )
    # is foreign key containing the user_id from nc_users table.
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id"),
        nullable=False
    )

    first_name = Column(String(50))
    middle_name = Column(String(50))
    last_name = Column(String(50))
    full_name = Column(String(100))

    dob = Column(DateTime(timezone=True))
    gender = Column(String(50))
    blood_group = Column(String(5))
    marital_status = Column(String(50))
    nationality = Column(String(50))
    # for false will be active user details and for true will be deleted user details.
    deleted = Column(Boolean)
    profile_photograph = Column(String(255))

    # uuid of user who created the entry in the table.
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    # UUID of user who updated the entry into the table.
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))

    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))









# # ---------------System / Metadata (Internal Use)------------------

# Candidate ID (auto-generated)
# Source of Application (Referral / Portal / Career Page)
# Created Date
# Last Updated Date
# Consent Flag (Data Privacy / GDPR / DPDP Act)]
# Data Retention Status