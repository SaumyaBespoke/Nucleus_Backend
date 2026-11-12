from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, Sequence, String, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_Identification(Base):
    __tablename__ = "nc_identification"
    __table_args__ = (
        Index(
            "uq_identification_active_type",
            "job_code",
            "id_type",
            unique=True,
            postgresql_where=text("deleted IS NOT TRUE"),
        ),
    )

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tcode = Column(
        Integer,
        Sequence("identification_code_seq", start=1, increment=1),
        unique=True,
        nullable=False,
        index=True,
    )
    employee_code = Column(Integer, ForeignKey("nc_employee_details.employee_code"), nullable=False)
    job_code = Column(UUID(as_uuid=True), ForeignKey("nc_employee_details.job_code"), nullable=False)

    id_type = Column(String(50))
    id_number = Column(String(512))
    issue_date = Column(Date)
    expiry_date = Column(Date)
    issuing_authority = Column(String(100))
    id_proof_flag = Column(Boolean, default=False)

    deleted = Column(Boolean, default=False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    updated_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    crdate_time = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    update_time = Column(DateTime(timezone=True))
