"""Give compensation its own integer sequence.

Revision ID: 20261120_19
Revises: 20261118_18

``nc_compensation_details.tcode`` previously had no server default. The ORM
called the shared user sequence when an insert omitted ``tcode``. This revision
adds ``compensation_code_seq``, aligns it to the current maximum ``tcode``, and
makes that sequence the column default. Existing ``tcode`` values are not
updated. The shared user sequence is not read or changed.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261120_19"
down_revision = "20261118_18"
branch_labels = None
depends_on = None

TABLE = "nc_compensation_details"
COLUMN = "tcode"
SEQUENCE = "compensation_code_seq"


def _scalar(statement):
    return op.get_bind().execute(sa.text(statement)).scalar()


def _sequence_exists() -> bool:
    return bool(_scalar(
        f"""
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.sequences
            WHERE sequence_schema = current_schema()
              AND sequence_name = '{SEQUENCE}'
        )
        """
    ))


def _column_default():
    return _scalar(
        f"""
        SELECT column_default
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = '{TABLE}'
          AND column_name = '{COLUMN}'
        """
    )


def _require_compensation_column() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        raise RuntimeError(
            "nc_compensation_details is missing. This revision follows "
            "20261118_18 and requires the table created by 6653aefa3eac."
        )
    columns = {column["name"] for column in inspector.get_columns(TABLE)}
    if COLUMN not in columns:
        raise RuntimeError("nc_compensation_details.tcode is missing.")


def upgrade() -> None:
    """Create, align, and attach compensation_code_seq without rewriting rows."""
    _require_compensation_column()
    current_default = _column_default()
    if current_default is not None and SEQUENCE not in current_default:
        raise RuntimeError(
            "nc_compensation_details.tcode already has a different default. "
            "No sequence or compensation row was changed."
        )
    if not _sequence_exists():
        op.execute(sa.text(f"CREATE SEQUENCE {SEQUENCE} START 1 INCREMENT 1"))
    # Empty table: setval(sequence, 1, false), so the next nextval returns 1.
    # Populated table: setval(sequence, max(tcode), true), so the next nextval
    # returns max(tcode) + 1. Repeating this does not change stored tcode values.
    op.execute(sa.text(
        f"""
        SELECT setval(
            '{SEQUENCE}'::regclass,
            COALESCE((SELECT MAX({COLUMN}) FROM {TABLE}), 1),
            (SELECT MAX({COLUMN}) FROM {TABLE}) IS NOT NULL
        )
        """
    ))
    if current_default is None:
        op.execute(sa.text(
            f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} "
            f"SET DEFAULT nextval('{SEQUENCE}'::regclass)"
        ))
    op.execute(sa.text(
        f"ALTER SEQUENCE {SEQUENCE} OWNED BY {TABLE}.{COLUMN}"
    ))


def downgrade() -> None:
    """Remove the compensation sequence and restore the column's prior default.

    The previous revision stored no server default on tcode. Its ORM mapping
    supplied the shared user sequence when tcode was omitted. Dropping this
    default restores that arrangement without attaching a new server default
    and without changing stored tcode values.
    """
    _require_compensation_column()
    current_default = _column_default()
    if current_default is not None and SEQUENCE in current_default:
        op.execute(sa.text(
            f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} DROP DEFAULT"
        ))
    if _sequence_exists():
        op.execute(sa.text(f"ALTER SEQUENCE {SEQUENCE} OWNED BY NONE"))
        op.execute(sa.text(f"DROP SEQUENCE {SEQUENCE}"))
