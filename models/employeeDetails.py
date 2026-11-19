import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from database import Base


class nc_EmployeeDetails(Base):
    __tablename__ = "nc_employee_details"

    # Employee identifiers
    job_code = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    employee_code = Column(
        Integer,
        Sequence("employee_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )

    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id"),
        nullable=False,
    )

    # LMS employment information
    reporting_manager_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id", ondelete="NO ACTION"),
        nullable=True,
    )

    date_of_joining = Column(Date, nullable=True)
    last_working_date = Column(Date, nullable=True)

    # Basic personal information
    first_name = Column(String(50))
    middle_name = Column(String(50))
    last_name = Column(String(50))
    full_name = Column(String(200))

    dob = Column(Date)
    gender = Column(String(20))
    blood_group = Column(String(10))
    marital_status = Column(String(20))
    nationality = Column(String(60))

    # Additional personal information
    father_name = Column(String(100))
    mother_name = Column(String(100))
    spouse_name = Column(String(100))
    marriage_date = Column(Date)

    # Disability information
    is_disabled = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    disability_detail = Column(String(255))

    # Consent information
    consent_given = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    consent_at = Column(DateTime(timezone=True))

    # Profile and record status
    deleted = Column(Boolean, default=False)
    profile_photograph = Column(String(255))

    # Audit information
    created_by = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id"),
    )
    updated_by = Column(
        UUID(as_uuid=True),
        ForeignKey("nc_user.user_id"),
    )

    crdate_time = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )
    update_time = Column(DateTime(timezone=True))

    # Database constraints and indexes
    __table_args__ = (
        CheckConstraint(
            "last_working_date IS NULL OR date_of_joining IS NULL "
            "OR last_working_date >= date_of_joining",
            name="ck_nc_employee_details_employment_dates",
        ),
        Index(
            "ix_nc_employee_details_reporting_manager_user_id",
            "reporting_manager_user_id",
        ),
    )