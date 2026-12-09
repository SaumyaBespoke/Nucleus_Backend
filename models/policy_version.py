"""Versions of the company policy document managed inside Nucleus.

Each upload, text edit or restore adds a row; exactly one row is current.
An uploaded file is kept in the storage provider recorded on its row
(``google_drive`` or ``s3``); older rows and edited text keep their bytes in
``content`` (provider ``database``).
The current version is also written to ``nc_leave_policy_document`` (the
record the assistant reads), so answers use the newest wording at once.
"""

import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import func

from database import Base


class nc_policy_version(Base):
    __tablename__ = "nc_policy_version"
    __table_args__ = (
        CheckConstraint("source IN ('upload', 'edit', 'restore')", name="ck_nc_policy_version_source"),
        CheckConstraint("version_number > 0", name="ck_nc_policy_version_number"),
        CheckConstraint(
            "storage_provider IN ('database', 'google_drive', 's3')",
            name="ck_nc_policy_version_storage_provider",
        ),
        CheckConstraint(
            "(storage_provider = 'database' AND content IS NOT NULL) OR "
            "(storage_provider <> 'database' AND nullif(btrim(storage_object_id), '') IS NOT NULL)",
            name="ck_nc_policy_version_storage_locator",
        ),
        Index("uq_nc_policy_version_number", "version_number", unique=True),
        Index(
            "uq_nc_policy_version_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    version_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    version_number = Column(Integer, nullable=False)
    title = Column(String(200), nullable=False)
    note = Column(String(500))
    source = Column(String(20), nullable=False)
    restored_from = Column(UUID(as_uuid=True), ForeignKey("nc_policy_version.version_id"))
    file_name = Column(String(255), nullable=False)
    mime_type = Column(String(150), nullable=False)
    content = Column(LargeBinary)  # only for storage_provider = 'database'
    storage_provider = Column(String(20), nullable=False, default="database", server_default=text("'database'"))
    storage_object_id = Column(String(1024))  # Drive file id or S3 object key
    file_size = Column(BigInteger)
    file_checksum_sha256 = Column(String(64))
    content_hash = Column(String(64), nullable=False)
    extracted_text = Column(Text, nullable=False)
    passages = Column(JSONB, nullable=False)
    structure_uncertain = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    is_current = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_by = Column(UUID(as_uuid=True), ForeignKey("nc_user.user_id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
