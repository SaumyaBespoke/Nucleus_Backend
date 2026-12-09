"""Record where each uploaded policy file is stored (database, Google Drive or AWS S3).

Backward compatible: every existing version keeps its bytes in ``content`` and
gets ``storage_provider = 'database'``. Nothing is copied or moved.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261209_32"
down_revision = "20261207_31"
branch_labels = None
depends_on = None

_TABLE = "nc_policy_version"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column("storage_provider", sa.String(20), nullable=False, server_default=sa.text("'database'")))
    op.add_column(_TABLE, sa.Column("storage_object_id", sa.String(1024), nullable=True))
    op.add_column(_TABLE, sa.Column("file_size", sa.BigInteger(), nullable=True))
    op.add_column(_TABLE, sa.Column("file_checksum_sha256", sa.String(64), nullable=True))
    op.alter_column(_TABLE, "content", existing_type=sa.LargeBinary(), nullable=True)
    op.create_check_constraint(
        "ck_nc_policy_version_storage_provider", _TABLE,
        "storage_provider IN ('database', 'google_drive', 's3')",
    )
    op.create_check_constraint(
        "ck_nc_policy_version_storage_locator", _TABLE,
        "(storage_provider = 'database' AND content IS NOT NULL) OR "
        "(storage_provider <> 'database' AND nullif(btrim(storage_object_id), '') IS NOT NULL)",
    )


def downgrade() -> None:
    # Refuses (NOT NULL violation) while any version lives only in cloud storage,
    # rather than silently losing where that file is.
    op.drop_constraint("ck_nc_policy_version_storage_locator", _TABLE, type_="check")
    op.drop_constraint("ck_nc_policy_version_storage_provider", _TABLE, type_="check")
    op.alter_column(_TABLE, "content", existing_type=sa.LargeBinary(), nullable=False)
    op.drop_column(_TABLE, "file_checksum_sha256")
    op.drop_column(_TABLE, "file_size")
    op.drop_column(_TABLE, "storage_object_id")
    op.drop_column(_TABLE, "storage_provider")
