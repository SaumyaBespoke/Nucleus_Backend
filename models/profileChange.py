from sqlalchemy import Column, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSON, UUID
from sqlalchemy.sql import func
from database import Base
import uuid


class nc_ProfileChange(Base):
    __tablename__ = "nc_profile_change"

    tid = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity = Column(String(50), nullable=False)
    record_id = Column(String(64), nullable=False)
    changed_fields = Column(JSON, nullable=False)
    actor = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    changed_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
