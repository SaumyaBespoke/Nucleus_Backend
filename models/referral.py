from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Boolean, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base

class nc_referral(Base):
    __tablename__ = "nc_referral"

    ref_code = Column(Integer, Sequence('user_code_seq', start=1, increment=1), index=True, nullable=False)
    job_id = Column(UUID(as_uuid=True), ForeignKey("nc_job_posting.job_id") )
    ref_id = Column(UUID(as_uuid=True), unique=True, nullable=False, primary_key=True, index=True)
    resource_type = Column(String(50), default="resume")
    resume_id = Column(String(255))
    name = Column(String(100))
    emailID = Column("emailID", String(50))
    domain = Column(String(50))
    techStack = Column(String(200))
    experience = Column(Integer)
    familiarity = Column(String(50))
    duration = Column(String(10))
    comments = Column(String(200))
    acknowledgement = Column(Boolean, default = True)
    currentStatus = Column(Integer, default = 0) # -1: Rejected,  0:Applied, 1: Inprocess, 5: Hired
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    referred_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    referred_byEmail= Column(String(50))
    f1 = Column(Integer)
    f2 = Column(String(50))
    f3 = Column(Boolean)
    f4 = Column(Integer)
    f5 = Column(String(50))
    f6 = Column(Boolean)
    
    user = relationship("nc_user", foreign_keys=[referred_by])
