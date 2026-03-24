from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid
from datetime import date


# # ---------------------------Contact information-------------

class nc_CompensationDetails(Base):
    __tablename__ = "nc_compensation_details"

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

    status = Column(Integer) # 0: Inactive, 1: Active
    basic_salary = Column(Integer)
    hra = Column(Integer)
    special_allowance = Column(Integer)
    bonus = Column(Integer)
    pf = Column(Integer)
    professional_tax = Column(Integer)
    tds = Column(Integer)
    net_pay = Column(Integer)    

    # uuid of user who created the entry in the table.
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    # UUID of user who updated the entry into the table.
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))

    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
