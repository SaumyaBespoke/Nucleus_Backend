from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base

class nc_referral(Base):
    __tablename__ = "nc_referral"

    job_id = Column(UUID(as_uuid=True), ForeignKey("nc_job_posting.job_id"), primary_key=True)
    ref_id = Column(String(255), unique=True, nullable=False, index=True)
    resource_type = Column(String(50), default="resume")
    resume_id = Column(String(255))
    action = Column(String(50))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    referred_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    
    user = relationship("nc_user", foreign_keys=[referred_by])
