"""Personal information columns, sequences, and related tables.

Revision ID: b7e3c1a09f21
Revises:
Create Date: 2026-11-12
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text
from sqlalchemy.dialects import postgresql

revision = "b7e3c1a09f21"
down_revision = None
branch_labels = None
depends_on = None


def _columns(table):
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(table):
        return set()
    return {column["name"] for column in insp.get_columns(table)}


def _has_table(table):
    return inspect(op.get_bind()).has_table(table)


def _add(table, column):
    if _has_table(table) and column.name not in _columns(table):
        op.add_column(table, column)


def _rename(table, old, new):
    columns = _columns(table)
    if old in columns and new not in columns:
        op.alter_column(table, old, new_column_name=new)


def _drop(table, name):
    if name in _columns(table):
        op.drop_column(table, name)


def _resolve_column(table, column):
    columns = _columns(table)
    if column in columns:
        return column
    for name in columns:
        if name.lower() == column.lower():
            return name
    return None


def _widen(table, column, ddl_type, cast):
    actual = _resolve_column(table, column)
    if actual is None:
        return
    op.execute(text(
        f'ALTER TABLE {table} ALTER COLUMN "{actual}" TYPE {ddl_type} USING "{actual}"::{cast}'
    ))


def _retarget_sequence(table, column, sequence):
    if not _has_table(table):
        return
    op.execute(text(f"CREATE SEQUENCE IF NOT EXISTS {sequence}"))
    op.execute(text(f"""
        SELECT setval(
            '{sequence}',
            COALESCE((SELECT MAX({column}) FROM {table}), 1),
            (SELECT MAX({column}) FROM {table}) IS NOT NULL
        )
    """))
    op.execute(text(
        f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT nextval('{sequence}')"
    ))
    op.execute(text(f"ALTER SEQUENCE {sequence} OWNED BY {table}.{column}"))


def upgrade():
    _add("nc_employee_details", sa.Column("father_name", sa.String(100)))
    _add("nc_employee_details", sa.Column("mother_name", sa.String(100)))
    _add("nc_employee_details", sa.Column("spouse_name", sa.String(100)))
    _add("nc_employee_details", sa.Column("marriage_date", sa.Date()))
    _add("nc_employee_details", sa.Column("is_disabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    _add("nc_employee_details", sa.Column("disability_detail", sa.String(255)))
    _add("nc_employee_details", sa.Column("consent_given", sa.Boolean(), nullable=False, server_default=sa.false()))
    _add("nc_employee_details", sa.Column("consent_at", sa.DateTime(timezone=True)))
    _widen("nc_employee_details", "blood_group", "VARCHAR(10)", "varchar(10)")
    _widen("nc_employee_details", "full_name", "VARCHAR(200)", "varchar(200)")
    _widen("nc_employee_details", "gender", "VARCHAR(20)", "varchar(20)")
    _widen("nc_employee_details", "marital_status", "VARCHAR(20)", "varchar(20)")
    _widen("nc_employee_details", "nationality", "VARCHAR(60)", "varchar(60)")
    _widen("nc_employee_details", "dob", "DATE", "date")

    for column, ddl in (
        ("personal_email", "VARCHAR(254)"),
        ("mobile_number", "VARCHAR(15)"),
        ("alternate_contact_number", "VARCHAR(20)"),
        ("current_address_line1", "VARCHAR(255)"),
        ("current_address_line2", "VARCHAR(255)"),
        ("permanent_address_line1", "VARCHAR(255)"),
        ("permanent_address_line2", "VARCHAR(255)"),
        ("current_city", "VARCHAR(100)"),
        ("current_state", "VARCHAR(100)"),
        ("current_country", "VARCHAR(100)"),
        ("permanent_city", "VARCHAR(100)"),
        ("permanent_state", "VARCHAR(100)"),
        ("permanent_country", "VARCHAR(100)"),
    ):
        _widen("nc_contact_details", column, ddl, "varchar")
    _widen("nc_contact_details", "current_postal_code", "VARCHAR(12)", "varchar")
    _widen("nc_contact_details", "permanent_postal_code", "VARCHAR(12)", "varchar")

    _widen("nc_family_details", "full_name", "VARCHAR(100)", "varchar(100)")
    _widen("nc_family_details", "gender", "VARCHAR(20)", "varchar(20)")
    _widen("nc_family_details", "dob", "DATE", "date")
    _add("nc_family_details", sa.Column("phone", sa.String(20)))
    _add("nc_family_details", sa.Column("occupation", sa.String(100)))
    _add("nc_family_details", sa.Column("address", sa.String(255)))

    _add("nc_bank_details", sa.Column("ifsc", sa.String(11)))
    _add("nc_bank_details", sa.Column("branch_name", sa.String(100)))
    _add("nc_bank_details", sa.Column("account_type", sa.String(20)))
    _add("nc_bank_details", sa.Column("account_holder_name", sa.String(100)))
    _add("nc_bank_details", sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()))
    _widen("nc_bank_details", "bankName", "VARCHAR(100)", "varchar(100)")
    _widen("nc_bank_details", "accountNumber", "VARCHAR(512)", "varchar(512)")

    _add("nc_identification", sa.Column("issue_date", sa.Date()))
    _add("nc_identification", sa.Column("expiry_date", sa.Date()))
    _add("nc_identification", sa.Column("issuing_authority", sa.String(100)))
    _widen("nc_identification", "id_number", "VARCHAR(512)", "varchar(512)")

    _rename("nc_online_presence", "LinkedIn_Profile", "linkedin_url")
    _rename("nc_online_presence", "GitHub", "github_url")
    _rename("nc_online_presence", "PortfolioWebsite", "portfolio_url")
    _rename("nc_online_presence", "PersonalBlog", "blog_url")
    for column in ("linkedin_url", "github_url", "portfolio_url", "blog_url"):
        _widen("nc_online_presence", column, "VARCHAR(255)", "varchar(255)")

    _retarget_sequence("nc_employee_details", "employee_code", "employee_code_seq")
    _retarget_sequence("nc_contact_details", "tcode", "contact_code_seq")
    _retarget_sequence("nc_bank_details", "tcode", "bank_code_seq")

    _create_emergency()
    _backfill_emergency()
    _drop("nc_contact_details", "emergency_contact_name")
    _drop("nc_contact_details", "emergency_contact_relationship")
    _drop("nc_contact_details", "emergency_contact_number")

    _create_education()
    _create_experience()
    _create_nominee()
    _create_document()
    _create_profile_change()
    _backfill_statutory_ids()
    _dedupe_and_index()


def _uuid_pk():
    return sa.Column("tid", postgresql.UUID(as_uuid=True), primary_key=True)


def _audit_columns():
    return [
        sa.Column("deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", postgresql.UUID(as_uuid=True)),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True)),
        sa.Column("crdate_time", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("update_time", sa.DateTime(timezone=True)),
    ]


def _owned_sequence(table, sequence):
    op.execute(text(f"CREATE SEQUENCE IF NOT EXISTS {sequence}"))
    op.execute(text(
        f"ALTER TABLE {table} ALTER COLUMN tcode SET DEFAULT nextval('{sequence}')"
    ))
    op.execute(text(f"ALTER SEQUENCE {sequence} OWNED BY {table}.tcode"))


def _create_emergency():
    if not _has_table("nc_employee_details") or _has_table("nc_emergency_contact"):
        return
    op.create_table(
        "nc_emergency_contact",
        _uuid_pk(),
        sa.Column("tcode", sa.Integer(), nullable=False),
        sa.Column("employee_code", sa.Integer(), sa.ForeignKey("nc_employee_details.employee_code"), nullable=False),
        sa.Column("job_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_employee_details.job_code"), nullable=False),
        sa.Column("contact_name", sa.String(100), nullable=False),
        sa.Column("relationship", sa.String(50), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_audit_columns(),
    )
    _owned_sequence("nc_emergency_contact", "emergency_code_seq")


def _create_education():
    if not _has_table("nc_employee_details") or _has_table("nc_education"):
        return
    op.create_table(
        "nc_education",
        _uuid_pk(),
        sa.Column("tcode", sa.Integer(), nullable=False),
        sa.Column("employee_code", sa.Integer(), sa.ForeignKey("nc_employee_details.employee_code"), nullable=False),
        sa.Column("job_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_employee_details.job_code"), nullable=False),
        sa.Column("institution", sa.String(200), nullable=False),
        sa.Column("degree", sa.String(150), nullable=False),
        sa.Column("specialization", sa.String(150)),
        sa.Column("start_year", sa.Integer(), nullable=False),
        sa.Column("end_year", sa.Integer()),
        sa.Column("score", sa.String(20)),
        sa.Column("score_type", sa.String(20)),
        sa.Column("document_id", postgresql.UUID(as_uuid=True)),
        *_audit_columns(),
    )
    _owned_sequence("nc_education", "education_code_seq")


def _create_experience():
    if not _has_table("nc_employee_details") or _has_table("nc_previous_employment"):
        return
    op.create_table(
        "nc_previous_employment",
        _uuid_pk(),
        sa.Column("tcode", sa.Integer(), nullable=False),
        sa.Column("employee_code", sa.Integer(), sa.ForeignKey("nc_employee_details.employee_code"), nullable=False),
        sa.Column("job_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_employee_details.job_code"), nullable=False),
        sa.Column("employer", sa.String(200), nullable=False),
        sa.Column("designation", sa.String(150), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date()),
        sa.Column("currently_working", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("location", sa.String(100)),
        sa.Column("document_id", postgresql.UUID(as_uuid=True)),
        *_audit_columns(),
    )
    _owned_sequence("nc_previous_employment", "experience_code_seq")


def _create_nominee():
    if not _has_table("nc_family_details") or _has_table("nc_nominee"):
        return
    op.create_table(
        "nc_nominee",
        _uuid_pk(),
        sa.Column("tcode", sa.Integer(), nullable=False),
        sa.Column("employee_code", sa.Integer(), sa.ForeignKey("nc_employee_details.employee_code"), nullable=False),
        sa.Column("job_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_employee_details.job_code"), nullable=False),
        sa.Column("family_tid", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_family_details.tid"), nullable=False),
        sa.Column("scheme", sa.String(20), nullable=False),
        sa.Column("share_percent", sa.Integer(), nullable=False),
        sa.Column("guardian_name", sa.String(100)),
        *_audit_columns(),
    )
    _owned_sequence("nc_nominee", "nominee_code_seq")


def _create_document():
    if not _has_table("nc_employee_details") or _has_table("nc_employee_document"):
        return
    op.create_table(
        "nc_employee_document",
        _uuid_pk(),
        sa.Column("tcode", sa.Integer(), nullable=False),
        sa.Column("employee_code", sa.Integer(), sa.ForeignKey("nc_employee_details.employee_code"), nullable=False),
        sa.Column("job_code", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_employee_details.job_code"), nullable=False),
        sa.Column("document_type", sa.String(40), nullable=False),
        sa.Column("file_path", sa.String(500), nullable=False),
        sa.Column("original_name", sa.String(255)),
        sa.Column("content_type", sa.String(100)),
        *_audit_columns(),
    )
    _owned_sequence("nc_employee_document", "document_code_seq")


def _create_profile_change():
    if not _has_table("nc_user") or _has_table("nc_profile_change"):
        return
    op.create_table(
        "nc_profile_change",
        sa.Column("tid", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("entity", sa.String(50), nullable=False),
        sa.Column("record_id", sa.String(64), nullable=False),
        sa.Column("changed_fields", postgresql.JSON(), nullable=False),
        sa.Column("actor", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def _backfill_emergency():
    if not _has_table("nc_emergency_contact") or not _has_table("nc_contact_details"):
        return
    if "emergency_contact_name" not in _columns("nc_contact_details"):
        return
    op.execute(text("""
        INSERT INTO nc_emergency_contact (
            tid, tcode, employee_code, job_code, contact_name, relationship, phone,
            is_primary, deleted, created_by, crdate_time
        )
        SELECT
            gen_random_uuid(),
            nextval('emergency_code_seq'),
            employee_code,
            job_code,
            emergency_contact_name,
            COALESCE(NULLIF(btrim(emergency_contact_relationship), ''), 'Other'),
            emergency_contact_number,
            TRUE,
            FALSE,
            created_by,
            NOW()
        FROM (
            SELECT DISTINCT ON (job_code)
                employee_code, job_code, emergency_contact_name,
                emergency_contact_relationship, emergency_contact_number, created_by
            FROM nc_contact_details
            WHERE deleted IS NOT TRUE
              AND emergency_contact_name IS NOT NULL
              AND btrim(emergency_contact_name) <> ''
              AND emergency_contact_number IS NOT NULL
              AND btrim(emergency_contact_number) <> ''
            ORDER BY job_code, crdate_time DESC NULLS LAST
        ) source
        WHERE NOT EXISTS (
            SELECT 1 FROM nc_emergency_contact existing
            WHERE existing.job_code = source.job_code
              AND existing.deleted IS NOT TRUE
        )
    """))


def _backfill_statutory_ids():
    if not _has_table("nc_bank_details") or not _has_table("nc_identification"):
        return
    op.execute(text("CREATE SEQUENCE IF NOT EXISTS identification_code_seq"))
    op.execute(text("""
        SELECT setval(
            'identification_code_seq',
            COALESCE((SELECT MAX(tcode) FROM nc_identification), 1),
            (SELECT EXISTS (SELECT 1 FROM nc_identification))
        )
    """))
    op.execute(text("""
        INSERT INTO nc_identification (
            tid, tcode, employee_code, job_code, id_type, id_number,
            id_proof_flag, deleted, created_by, crdate_time
        )
        SELECT
            gen_random_uuid(),
            nextval('identification_code_seq'),
            employee_code,
            job_code,
            'PAN',
            upper(btrim(pan_number)),
            FALSE,
            FALSE,
            created_by,
            NOW()
        FROM nc_bank_details
        WHERE pan_number IS NOT NULL
          AND btrim(pan_number) <> ''
          AND NOT EXISTS (
              SELECT 1 FROM nc_identification existing
              WHERE existing.job_code = nc_bank_details.job_code
                AND existing.id_type = 'PAN'
                AND existing.deleted IS NOT TRUE
          )
    """))
    op.execute(text("""
        INSERT INTO nc_identification (
            tid, tcode, employee_code, job_code, id_type, id_number,
            id_proof_flag, deleted, created_by, crdate_time
        )
        SELECT
            gen_random_uuid(),
            nextval('identification_code_seq'),
            employee_code,
            job_code,
            'UAN',
            btrim(uan_number),
            FALSE,
            FALSE,
            created_by,
            NOW()
        FROM nc_bank_details
        WHERE uan_number IS NOT NULL
          AND btrim(uan_number) <> ''
          AND NOT EXISTS (
              SELECT 1 FROM nc_identification existing
              WHERE existing.job_code = nc_bank_details.job_code
                AND existing.id_type = 'UAN'
                AND existing.deleted IS NOT TRUE
          )
    """))


def _keep_newest(table):
    if not _has_table(table) or "deleted" not in _columns(table):
        return
    op.execute(text(f"""
        WITH ranked AS (
            SELECT tid,
                   row_number() OVER (
                       PARTITION BY job_code
                       ORDER BY crdate_time DESC NULLS LAST
                   ) AS rn
            FROM {table}
            WHERE deleted IS NOT TRUE
        )
        UPDATE {table} AS target
        SET deleted = TRUE
        FROM ranked
        WHERE target.tid = ranked.tid
          AND ranked.rn > 1
    """))


def _dedupe_and_index():
    _keep_newest("nc_contact_details")
    _keep_newest("nc_bank_details")
    _keep_newest("nc_online_presence")
    if _has_table("nc_identification"):
        op.execute(text("""
            WITH ranked AS (
                SELECT tid,
                       row_number() OVER (
                           PARTITION BY job_code, id_type
                           ORDER BY crdate_time DESC NULLS LAST
                       ) AS rn
                FROM nc_identification
                WHERE deleted IS NOT TRUE
            )
            UPDATE nc_identification AS target
            SET deleted = TRUE
            FROM ranked
            WHERE target.tid = ranked.tid
              AND ranked.rn > 1
        """))
    statements = (
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_contact_active_job
        ON nc_contact_details (job_code)
        WHERE deleted IS NOT TRUE
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_bank_active_job
        ON nc_bank_details (job_code)
        WHERE deleted IS NOT TRUE
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_online_active_job
        ON nc_online_presence (job_code)
        WHERE deleted IS NOT TRUE
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_identification_active_type
        ON nc_identification (job_code, id_type)
        WHERE deleted IS NOT TRUE
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_emergency_primary
        ON nc_emergency_contact (job_code)
        WHERE is_primary IS TRUE AND deleted IS NOT TRUE
        """,
    )
    for statement in statements:
        table = statement.split(" ON ", 1)[1].split(" ", 1)[0]
        if _has_table(table):
            op.execute(text(statement))


def downgrade():
    for name in (
        "uq_emergency_primary",
        "uq_identification_active_type",
        "uq_online_active_job",
        "uq_bank_active_job",
        "uq_contact_active_job",
    ):
        op.execute(text(f"DROP INDEX IF EXISTS {name}"))
    for table in (
        "nc_profile_change",
        "nc_employee_document",
        "nc_nominee",
        "nc_previous_employment",
        "nc_education",
        "nc_emergency_contact",
    ):
        if _has_table(table):
            op.drop_table(table)
    for sequence in (
        "document_code_seq",
        "nominee_code_seq",
        "experience_code_seq",
        "education_code_seq",
        "emergency_code_seq",
    ):
        op.execute(text(f"DROP SEQUENCE IF EXISTS {sequence}"))

    _rename("nc_online_presence", "linkedin_url", "LinkedIn_Profile")
    _rename("nc_online_presence", "github_url", "GitHub")
    _rename("nc_online_presence", "portfolio_url", "PortfolioWebsite")
    _rename("nc_online_presence", "blog_url", "PersonalBlog")

    for table, column in (
        ("nc_employee_details", "father_name"),
        ("nc_employee_details", "mother_name"),
        ("nc_employee_details", "spouse_name"),
        ("nc_employee_details", "marriage_date"),
        ("nc_employee_details", "is_disabled"),
        ("nc_employee_details", "disability_detail"),
        ("nc_employee_details", "consent_given"),
        ("nc_employee_details", "consent_at"),
        ("nc_family_details", "phone"),
        ("nc_family_details", "occupation"),
        ("nc_family_details", "address"),
        ("nc_bank_details", "ifsc"),
        ("nc_bank_details", "branch_name"),
        ("nc_bank_details", "account_type"),
        ("nc_bank_details", "account_holder_name"),
        ("nc_bank_details", "deleted"),
        ("nc_identification", "issue_date"),
        ("nc_identification", "expiry_date"),
        ("nc_identification", "issuing_authority"),
    ):
        _drop(table, column)

    if _has_table("nc_contact_details") and "emergency_contact_name" not in _columns("nc_contact_details"):
        op.add_column("nc_contact_details", sa.Column("emergency_contact_name", sa.String(50)))
        op.add_column("nc_contact_details", sa.Column("emergency_contact_relationship", sa.String(50)))
        op.add_column("nc_contact_details", sa.Column("emergency_contact_number", sa.String(20)))

    for table, column in (
        ("nc_employee_details", "employee_code"),
        ("nc_contact_details", "tcode"),
        ("nc_bank_details", "tcode"),
    ):
        if _has_table(table):
            op.execute(text(
                f"ALTER TABLE {table} ALTER COLUMN {column} SET DEFAULT nextval('user_code_seq')"
            ))
