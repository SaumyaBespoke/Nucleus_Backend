from sqlalchemy import Column, Integer, String, DateTime, ForeignKey, JSON, Sequence
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import uuid

class nc_user(Base):
    __tablename__ = "nc_user"

    user_code = Column(Integer, Sequence('user_code_seq', start=1, increment=1), index=True, nullable=False)
    user_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    accessLevel = Column(Integer, default = 1, nullable=False)
    emailID = Column("emailID", String(50))
    status = Column(Integer, default = 1)
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


