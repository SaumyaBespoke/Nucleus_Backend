"""Personal information columns, sequences, and related tables.

Revision ID: b7e3c1a09f21
Revises: 6653aefa3eac
Create Date: 2026-11-12

Data preservation
-----------------
Contact, bank, online-presence, and identification rows are not deleted.
``deleted IS NULL`` is active, matching ``deleted IS NOT TRUE``. Within each
active group the row with the greatest ``crdate_time`` stays active. Equal
timestamps use ``tid DESC`` as the tie-breaker. Older active rows are marked
``deleted = TRUE``.

The same ranking is printed before those updates. Operators can preview it,
without changing data, by running
``scripts/report_personal_information_duplicates.sql`` while the database is
still at revision 6653aefa3eac.

Every eligible legacy emergency contact is copied into ``nc_emergency_contact``.
The legacy columns on ``nc_contact_details`` stay in place. A blank
relationship becomes ``Other``; any other relationship is trimmed and kept.
Calling the copy again does not insert a second row for the same employee,
name, relationship, and phone.

``pan_number`` and ``uan_number`` stay on ``nc_bank_details``. A valid value is
copied into ``nc_identification`` only when that employee has no active
identification of the same type. Existing identification values are not
updated. Null, blank, whitespace-only, and invalid values stay on the bank
row and are not copied.

Sequences
---------
``employee_code_seq``, ``contact_code_seq``, and ``bank_code_seq`` are created
here. ``identification_code_seq``, ``online_code_seq``, and ``family_code_seq``
already belong to the initial schema and are attached, not recreated.
Each sequence is aligned to ``MAX(identifier)`` before a default is set and
before ``nextval`` is used, so the next value is greater than every stored
identifier. ``user_code_seq`` is shared by unrelated tables and is only read
so this migration can prove it did not change.

Downgrade
---------
Downgrade refuses to drop a new table that contains rows, and refuses to drop
a new column that holds a value the previous revision cannot store. Emergency
contacts are written back into a blank legacy slot when one value fits there.
If a contact cannot be stored, downgrade stops and leaves the table in place.

Intentionally irreversible once upgrade has committed:

- Widened column types are not narrowed. ``dob`` becomes ``DATE``: the
  calendar date is kept and the time of day is dropped, because the employee
  and family models store a date.
- Identification rows created by the PAN/UAN copy are kept. Deleting them
  would destroy data, and revision 6653aefa3eac already has
  ``nc_identification``. The bank columns are kept as well.
- Contact, online-presence, and identification rows marked deleted stay
  deleted. Those tables already had a ``deleted`` column.
- ``is_primary`` has no legacy column. It is discarded only after the contact
  itself is stored in the legacy columns, or downgrade refuses to continue.
- ``user_code_seq`` is not modified. Employee, contact, and bank defaults
  added here are removed. The previous revision did not define those defaults,
  so downgrade does not point them at ``user_code_seq``.
"""
from __future__ import annotations

import re
import sys

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision = "b7e3c1a09f21"
down_revision = "6653aefa3eac"
branch_labels = None
depends_on = None

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DDL = re.compile(r"^[A-Za-z0-9(), ]+$")
_RANK = "crdate_time DESC NULLS LAST, tid DESC"
_ACTIVE = "deleted IS NOT TRUE"
_PAN = "^[A-Z]{5}[0-9]{4}[A-Z]$"
_UAN = "^[0-9]{12}$"

_INITIAL_SEQUENCES = (
    "user_code_seq",
    "client_code_seq",
    "family_code_seq",
    "identification_code_seq",
    "online_code_seq",
    "payslip_code_seq",
)
_NEW_SEQUENCES = (
    "employee_code_seq",
    "contact_code_seq",
    "bank_code_seq",
    "emergency_code_seq",
    "education_code_seq",
    "experience_code_seq",
    "nominee_code_seq",
    "document_code_seq",
)
_REQUIRED_TABLES = (
    "nc_user",
    "nc_employee_details",
    "nc_contact_details",
    "nc_family_details",
    "nc_bank_details",
    "nc_identification",
    "nc_online_presence",
)
_REQUIRED_COLUMNS = {
    "nc_user": ("user_id",),
    "nc_employee_details": (
        "employee_code",
        "job_code",
        "blood_group",
        "full_name",
        "gender",
        "marital_status",
        "nationality",
        "dob",
    ),
    "nc_contact_details": (
        "tid",
        "tcode",
        "employee_code",
        "job_code",
        "deleted",
        "created_by",
        "crdate_time",
        "personal_email",
        "mobile_number",
        "alternate_contact_number",
        "current_address_line1",
        "current_address_line2",
        "current_city",
        "current_state",
        "current_country",
        "current_postal_code",
        "permanent_address_line1",
        "permanent_address_line2",
        "permanent_city",
        "permanent_state",
        "permanent_country",
        "permanent_postal_code",
        "emergency_contact_name",
        "emergency_contact_relationship",
        "emergency_contact_number",
    ),
    "nc_family_details": ("tcode", "full_name", "gender", "dob"),
    "nc_bank_details": (
        "tid",
        "tcode",
        "employee_code",
        "job_code",
        "created_by",
        "crdate_time",
        "bankName",
        "accountNumber",
        "pan_number",
        "uan_number",
    ),
    "nc_identification": (
        "tid",
        "tcode",
        "employee_code",
        "job_code",
        "id_type",
        "id_number",
        "deleted",
        "created_by",
        "crdate_time",
    ),
    "nc_online_presence": (
        "tid",
        "tcode",
        "employee_code",
        "job_code",
        "deleted",
        "crdate_time",
    ),
}
_IRREVERSIBLE_TABLES = (
    (
        "nc_education",
        "education rows have no equivalent in revision 6653aefa3eac",
    ),
    (
        "nc_previous_employment",
        "previous-employment rows have no equivalent in revision 6653aefa3eac",
    ),
    (
        "nc_nominee",
        "nominee rows have no equivalent in revision 6653aefa3eac",
    ),
    (
        "nc_employee_document",
        "employee-document rows have no equivalent in revision 6653aefa3eac",
    ),
    (
        "nc_profile_change",
        "profile-change rows have no equivalent in revision 6653aefa3eac",
    ),
)
_COLUMN_GUARDS = (
    (
        "nc_employee_details",
        (
            "father_name",
            "mother_name",
            "spouse_name",
            "marriage_date",
            "is_disabled",
            "disability_detail",
            "consent_given",
            "consent_at",
        ),
        """
        father_name IS NOT NULL
        OR mother_name IS NOT NULL
        OR spouse_name IS NOT NULL
        OR marriage_date IS NOT NULL
        OR disability_detail IS NOT NULL
        OR consent_at IS NOT NULL
        OR is_disabled IS TRUE
        OR consent_given IS TRUE
        """,
        "store personal information revision 6653aefa3eac cannot represent",
    ),
    (
        "nc_family_details",
        ("phone", "occupation", "address"),
        "phone IS NOT NULL OR occupation IS NOT NULL OR address IS NOT NULL",
        "store family details revision 6653aefa3eac cannot represent",
    ),
    (
        "nc_bank_details",
        ("ifsc", "branch_name", "account_type", "account_holder_name", "deleted"),
        """
        ifsc IS NOT NULL
        OR branch_name IS NOT NULL
        OR account_type IS NOT NULL
        OR account_holder_name IS NOT NULL
        OR deleted IS TRUE
        """,
        "store bank details or a soft-delete revision 6653aefa3eac cannot represent",
    ),
    (
        "nc_identification",
        ("issue_date", "expiry_date", "issuing_authority"),
        """
        issue_date IS NOT NULL
        OR expiry_date IS NOT NULL
        OR issuing_authority IS NOT NULL
        """,
        "store identification details revision 6653aefa3eac cannot represent",
    ),
)


def _fail(message):
    raise RuntimeError(f"Refusing to continue revision {revision}: {message}")


def _fail_downgrade(message):
    raise RuntimeError(f"Refusing to downgrade revision {revision}: {message}")


def _assert_identifier(identifier):
    if not isinstance(identifier, str) or _IDENT.fullmatch(identifier) is None:
        _fail(f"unsafe SQL identifier {identifier!r}.")
    return identifier


def _quote(identifier):
    return f'"{_assert_identifier(identifier)}"'


def _execute(statement, **params):
    return op.get_bind().execute(text(statement), params)


def _has_table(table):
    found = _execute(
        """
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = current_schema()
          AND table_name = :table
          AND table_type = 'BASE TABLE'
        """,
        table=table,
    ).scalar()
    return found is not None


def _columns(table):
    return set(_execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = :table
        """,
        table=table,
    ).scalars())


def _require_table(table):
    _assert_identifier(table)
    if not _has_table(table):
        _fail(
            f"required table {table} is missing. Apply revision "
            f"{down_revision} so the initial schema exists, then rerun "
            "this migration."
        )


def _actual_column(table, column):
    _require_table(table)
    columns = _columns(table)
    if column in columns:
        return column
    matches = [name for name in columns if name.lower() == column.lower()]
    if len(matches) == 1:
        return matches[0]
    _fail(f"required column {table}.{column} is missing.")


def _require_column(table, column):
    return _actual_column(table, column)


def _require_base_schema():
    for table in _REQUIRED_TABLES:
        _require_table(table)
        for column in _REQUIRED_COLUMNS[table]:
            _require_column(table, column)


def _sequence_exists(sequence):
    _assert_identifier(sequence)
    found = _execute(
        """
        SELECT 1
        FROM pg_class AS sequence_row
        JOIN pg_namespace AS namespace
          ON namespace.oid = sequence_row.relnamespace
        WHERE sequence_row.relkind = 'S'
          AND sequence_row.relname = :name
          AND namespace.nspname = current_schema()
        """,
        name=sequence,
    ).scalar()
    return found is not None


def _require_sequences(names, reason, *, downgrade=False):
    missing = [name for name in names if not _sequence_exists(name)]
    if missing:
        refuse = _fail_downgrade if downgrade else _fail
        refuse(
            f"required sequence(s) {', '.join(missing)} are missing from the "
            f"current schema. {reason}"
        )


def _sequence_owner(sequence):
    rows = _execute(
        """
        SELECT table_row.relname AS table_name,
               attribute.attname AS column_name
        FROM pg_class AS sequence_row
        JOIN pg_namespace AS namespace
          ON namespace.oid = sequence_row.relnamespace
        LEFT JOIN pg_depend AS dependency
          ON dependency.objid = sequence_row.oid
         AND dependency.deptype = 'a'
         AND dependency.refobjsubid > 0
        LEFT JOIN pg_class AS table_row
          ON table_row.oid = dependency.refobjid
        LEFT JOIN pg_attribute AS attribute
          ON attribute.attrelid = table_row.oid
         AND attribute.attnum = dependency.refobjsubid
        WHERE sequence_row.relkind = 'S'
          AND sequence_row.relname = :name
          AND namespace.nspname = current_schema()
        """,
        name=sequence,
    ).mappings().all()
    owners = {
        (row["table_name"], row["column_name"])
        for row in rows
        if row["table_name"] is not None and row["column_name"] is not None
    }
    if not owners:
        return None
    if len(owners) == 1:
        return next(iter(owners))
    _fail(f"sequence {sequence} has multiple owners: {sorted(owners)}.")


def _user_code_defaults():
    rows = _execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND column_default LIKE '%user_code_seq%'
        """
    ).mappings()
    return frozenset((row["table_name"], row["column_name"]) for row in rows)


def _shared_sequence_state():
    if not _sequence_exists("user_code_seq"):
        _fail(
            "shared sequence user_code_seq is missing. This migration will "
            "not recreate or replace it."
        )
    last_value, is_called = _execute(
        'SELECT last_value, is_called FROM "user_code_seq"'
    ).one()
    return (
        int(last_value),
        bool(is_called),
        _sequence_owner("user_code_seq"),
        _user_code_defaults(),
    )


def _assert_shared_sequence_unchanged(before, *, downgrade=False):
    after = _shared_sequence_state()
    if after != before:
        refuse = _fail_downgrade if downgrade else _fail
        refuse(
            "shared sequence user_code_seq changed. "
            f"Before={before!r}. After={after!r}. "
            "This sequence is used by unrelated tables and must not be reset, "
            "consumed, reowned, or attached as a new column default."
        )


def _add(table, column):
    _require_table(table)
    if column.name in _columns(table):
        return
    op.add_column(table, column)


def _rename(table, old, new):
    _require_table(table)
    columns = _columns(table)
    if old in columns and new in columns:
        _fail(f"{table} has both {old} and {new}.")
    if old in columns:
        op.alter_column(table, old, new_column_name=new)
        return
    if new in columns:
        return
    _fail(
        f"required column {table}.{old} is missing, and its renamed form "
        f"{new} is missing too."
    )


def _rename_back(table, old, new):
    _require_table(table)
    columns = _columns(table)
    if new in columns and old not in columns:
        op.alter_column(table, new, new_column_name=old)
        return
    if old in columns and new not in columns:
        return
    _fail_downgrade(
        f"{table} column rename cannot be reversed. Expected {new} or {old}, "
        f"found {sorted(columns)}."
    )


def _widen(table, column, ddl_type, cast):
    if _DDL.fullmatch(ddl_type) is None or _DDL.fullmatch(cast) is None:
        _fail(f"unsafe column type {ddl_type!r} / {cast!r}.")
    actual = _actual_column(table, column)
    _execute(
        f"ALTER TABLE {_quote(table)} ALTER COLUMN {_quote(actual)} "
        f"TYPE {ddl_type} USING {_quote(actual)}::{cast}"
    )


def _refuse_values_longer_than(table, column, limit):
    actual = _actual_column(table, column)
    count = _execute(
        f"""
        SELECT COUNT(*)
        FROM {_quote(table)}
        WHERE {_quote(actual)} IS NOT NULL
          AND length({_quote(actual)}::text) > :limit
        """,
        limit=limit,
    ).scalar()
    if count:
        _fail(
            f"{table}.{actual} has {count} value(s) longer than {limit} "
            "characters. Shorten those values before upgrading."
        )


def _align_sequence(sequence, table, column):
    _assert_identifier(sequence)
    _require_column(table, column)
    _execute(
        f"""
        SELECT setval(
            '{sequence}'::regclass,
            COALESCE((SELECT MAX({_quote(column)}) FROM {_quote(table)}), 1),
            (SELECT MAX({_quote(column)}) FROM {_quote(table)}) IS NOT NULL
        )
        """
    )


def _bind_sequence(table, column, sequence):
    owner = _sequence_owner(sequence)
    expected = (table, column)
    if owner not in (None, expected):
        _fail(
            f"sequence {sequence} is owned by {owner[0]}.{owner[1]}, "
            f"not {table}.{column}."
        )
    _align_sequence(sequence, table, column)
    _execute(
        f"ALTER TABLE {_quote(table)} ALTER COLUMN {_quote(column)} "
        f"SET DEFAULT nextval('{sequence}'::regclass)"
    )
    _execute(
        f"ALTER SEQUENCE {_quote(sequence)} OWNED BY "
        f"{_quote(table)}.{_quote(column)}"
    )


def _install_new_sequence(table, column, sequence):
    _require_column(table, column)
    _execute(f"CREATE SEQUENCE IF NOT EXISTS {_quote(sequence)}")
    _bind_sequence(table, column, sequence)


def _attach_existing_sequence(table, column, sequence):
    if not _sequence_exists(sequence):
        _fail(
            f"sequence {sequence} is missing. It belongs to revision "
            f"{down_revision} and this migration will not recreate it."
        )
    _bind_sequence(table, column, sequence)


def _drop_default(table, column):
    _require_column(table, column)
    default = _execute(
        """
        SELECT column_default
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = :table
          AND column_name = :column
        """,
        table=table,
        column=column,
    ).scalar()
    if default is not None:
        _execute(
            f"ALTER TABLE {_quote(table)} ALTER COLUMN {_quote(column)} DROP DEFAULT"
        )


def _drop_sequence(sequence):
    if _sequence_exists(sequence):
        _execute(f"DROP SEQUENCE {_quote(sequence)}")


def _detach_existing_sequence(table, column, sequence):
    _drop_default(table, column)
    if not _sequence_exists(sequence):
        _fail_downgrade(
            f"sequence {sequence} is missing. Downgrade must keep the "
            "sequences created by revision 6653aefa3eac and will not recreate one."
        )
    _execute(f"ALTER SEQUENCE {_quote(sequence)} OWNED BY NONE")


def upgrade():
    _require_base_schema()
    _require_sequences(
        _INITIAL_SEQUENCES,
        "This migration will not recreate sequences owned by the initial schema.",
    )
    before_shared_sequence = _shared_sequence_state()

    _add("nc_employee_details", sa.Column("father_name", sa.String(100)))
    _add("nc_employee_details", sa.Column("mother_name", sa.String(100)))
    _add("nc_employee_details", sa.Column("spouse_name", sa.String(100)))
    _add("nc_employee_details", sa.Column("marriage_date", sa.Date()))
    _add("nc_employee_details", sa.Column(
        "is_disabled", sa.Boolean(), nullable=False, server_default=sa.false(),
    ))
    _add("nc_employee_details", sa.Column("disability_detail", sa.String(255)))
    _add("nc_employee_details", sa.Column(
        "consent_given", sa.Boolean(), nullable=False, server_default=sa.false(),
    ))
    _add("nc_employee_details", sa.Column("consent_at", sa.DateTime(timezone=True)))
    _refuse_values_longer_than("nc_employee_details", "gender", 20)
    _refuse_values_longer_than("nc_employee_details", "marital_status", 20)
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
    _add("nc_bank_details", sa.Column(
        "deleted", sa.Boolean(), nullable=False, server_default=sa.false(),
    ))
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

    _install_new_sequence("nc_employee_details", "employee_code", "employee_code_seq")
    _install_new_sequence("nc_contact_details", "tcode", "contact_code_seq")
    _install_new_sequence("nc_bank_details", "tcode", "bank_code_seq")
    _attach_existing_sequence("nc_family_details", "tcode", "family_code_seq")
    _attach_existing_sequence("nc_online_presence", "tcode", "online_code_seq")
    _attach_existing_sequence("nc_identification", "tcode", "identification_code_seq")

    _create_emergency()
    _create_education()
    _create_experience()
    _create_nominee()
    _create_document()
    _create_profile_change()
    _backfill_emergency()
    _backfill_statutory_ids()
    _dedupe_and_index()

    _require_sequences(
        _NEW_SEQUENCES,
        "The employee-details sequences were not created.",
    )
    _assert_shared_sequence_unchanged(before_shared_sequence)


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


def _create_when_missing(table, required_columns, create):
    if _has_table(table):
        missing = [column for column in required_columns if column not in _columns(table)]
        if missing:
            _fail(
                f"{table} exists but is missing required column(s): "
                f"{', '.join(missing)}."
            )
        return
    create()


def _create_emergency():
    _require_table("nc_employee_details")

    def create():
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
        _install_new_sequence("nc_emergency_contact", "tcode", "emergency_code_seq")

    _create_when_missing(
        "nc_emergency_contact",
        (
            "tid", "tcode", "employee_code", "job_code", "contact_name",
            "relationship", "phone", "is_primary", "deleted", "created_by",
            "crdate_time",
        ),
        create,
    )


def _create_education():
    _require_table("nc_employee_details")

    def create():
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
        _install_new_sequence("nc_education", "tcode", "education_code_seq")

    _create_when_missing(
        "nc_education",
        ("tid", "tcode", "employee_code", "job_code", "institution", "degree", "start_year"),
        create,
    )


def _create_experience():
    _require_table("nc_employee_details")

    def create():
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
        _install_new_sequence("nc_previous_employment", "tcode", "experience_code_seq")

    _create_when_missing(
        "nc_previous_employment",
        ("tid", "tcode", "employee_code", "job_code", "employer", "designation", "start_date"),
        create,
    )


def _create_nominee():
    _require_table("nc_family_details")

    def create():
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
        _install_new_sequence("nc_nominee", "tcode", "nominee_code_seq")

    _create_when_missing(
        "nc_nominee",
        ("tid", "tcode", "employee_code", "job_code", "family_tid", "scheme", "share_percent"),
        create,
    )


def _create_document():
    _require_table("nc_employee_details")

    def create():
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
        _install_new_sequence("nc_employee_document", "tcode", "document_code_seq")

    _create_when_missing(
        "nc_employee_document",
        ("tid", "tcode", "employee_code", "job_code", "document_type", "file_path"),
        create,
    )


def _create_profile_change():
    _require_table("nc_user")

    def create():
        op.create_table(
            "nc_profile_change",
            sa.Column("tid", postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column("entity", sa.String(50), nullable=False),
            sa.Column("record_id", sa.String(64), nullable=False),
            sa.Column("changed_fields", postgresql.JSON(), nullable=False),
            sa.Column("actor", postgresql.UUID(as_uuid=True), sa.ForeignKey("nc_user.user_id"), nullable=False),
            sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )

    _create_when_missing(
        "nc_profile_change",
        ("tid", "entity", "record_id", "changed_fields", "actor", "changed_at"),
        create,
    )


def _backfill_emergency():
    _require_table("nc_emergency_contact")
    _require_table("nc_contact_details")
    for column in (
        "emergency_contact_name",
        "emergency_contact_relationship",
        "emergency_contact_number",
        "employee_code",
        "job_code",
        "deleted",
        "created_by",
        "crdate_time",
        "tid",
    ):
        _require_column("nc_contact_details", column)
    if not _sequence_exists("emergency_code_seq"):
        _fail("sequence emergency_code_seq is missing, so emergency contacts cannot be copied.")
    _align_sequence("emergency_code_seq", "nc_emergency_contact", "tcode")
    _execute(
        """
        WITH eligible AS (
            SELECT
                tid,
                employee_code,
                job_code,
                btrim(emergency_contact_name) AS contact_name,
                COALESCE(
                    NULLIF(btrim(emergency_contact_relationship), ''),
                    'Other'
                ) AS relationship,
                btrim(emergency_contact_number) AS phone,
                created_by,
                crdate_time,
                row_number() OVER (
                    PARTITION BY job_code
                    ORDER BY crdate_time DESC NULLS LAST, tid DESC
                ) AS rn
            FROM nc_contact_details
            WHERE deleted IS NOT TRUE
              AND emergency_contact_name IS NOT NULL
              AND btrim(emergency_contact_name) <> ''
              AND emergency_contact_number IS NOT NULL
              AND btrim(emergency_contact_number) <> ''
        ),
        prepared AS (
            SELECT
                eligible.employee_code,
                eligible.job_code,
                eligible.contact_name,
                eligible.relationship,
                eligible.phone,
                eligible.created_by,
                eligible.crdate_time,
                (
                    eligible.rn = 1
                    AND NOT EXISTS (
                        SELECT 1
                        FROM nc_emergency_contact AS existing_primary
                        WHERE existing_primary.job_code = eligible.job_code
                          AND existing_primary.is_primary IS TRUE
                          AND existing_primary.deleted IS NOT TRUE
                    )
                ) AS is_primary
            FROM eligible
        )
        INSERT INTO nc_emergency_contact (
            tid, tcode, employee_code, job_code, contact_name, relationship,
            phone, is_primary, deleted, created_by, crdate_time
        )
        SELECT
            gen_random_uuid(),
            nextval('emergency_code_seq'),
            prepared.employee_code,
            prepared.job_code,
            prepared.contact_name,
            prepared.relationship,
            prepared.phone,
            prepared.is_primary,
            FALSE,
            prepared.created_by,
            COALESCE(prepared.crdate_time, NOW())
        FROM prepared
        WHERE NOT EXISTS (
            SELECT 1
            FROM nc_emergency_contact AS existing
            WHERE existing.job_code = prepared.job_code
              AND existing.contact_name = prepared.contact_name
              AND existing.relationship = prepared.relationship
              AND existing.phone = prepared.phone
        )
        """
    )


def _normalized(column):
    _assert_identifier(column)
    # Colons are escaped so SQLAlchemy does not treat :space as a bind name.
    return f"regexp_replace(btrim({column}), '[[\\:space\\:]]+', '', 'g')"


def _backfill_statutory_ids():
    _require_table("nc_bank_details")
    _require_table("nc_identification")
    for column in ("pan_number", "uan_number", "employee_code", "job_code", "deleted", "created_by", "crdate_time", "tid"):
        _require_column("nc_bank_details", column)
    for column in ("id_type", "id_number", "deleted", "job_code"):
        _require_column("nc_identification", column)
    _attach_existing_sequence("nc_identification", "tcode", "identification_code_seq")
    pan = f"upper({_normalized('pan_number')})"
    uan = _normalized("uan_number")
    _execute(
        f"""
        WITH eligible AS (
            SELECT
                employee_code,
                job_code,
                created_by,
                crdate_time,
                {pan} AS id_number,
                row_number() OVER (
                    PARTITION BY job_code
                    ORDER BY {_RANK}
                ) AS rn
            FROM nc_bank_details
            WHERE deleted IS NOT TRUE
              AND pan_number IS NOT NULL
              AND btrim(pan_number) <> ''
              AND {pan} ~ :pattern
        )
        INSERT INTO nc_identification (
            tid, tcode, employee_code, job_code, id_type, id_number,
            id_proof_flag, deleted, created_by, crdate_time
        )
        SELECT
            gen_random_uuid(),
            nextval('identification_code_seq'),
            eligible.employee_code,
            eligible.job_code,
            'PAN',
            eligible.id_number,
            FALSE,
            eligible.rn > 1,
            eligible.created_by,
            COALESCE(eligible.crdate_time, NOW())
        FROM eligible
        WHERE NOT EXISTS (
            SELECT 1
            FROM nc_identification AS existing
            WHERE existing.job_code = eligible.job_code
              AND existing.id_type = 'PAN'
              AND existing.deleted IS NOT TRUE
        )
        """,
        pattern=_PAN,
    )
    _execute(
        f"""
        WITH eligible AS (
            SELECT
                employee_code,
                job_code,
                created_by,
                crdate_time,
                {uan} AS id_number,
                row_number() OVER (
                    PARTITION BY job_code
                    ORDER BY {_RANK}
                ) AS rn
            FROM nc_bank_details
            WHERE deleted IS NOT TRUE
              AND uan_number IS NOT NULL
              AND btrim(uan_number) <> ''
              AND {uan} ~ :pattern
        )
        INSERT INTO nc_identification (
            tid, tcode, employee_code, job_code, id_type, id_number,
            id_proof_flag, deleted, created_by, crdate_time
        )
        SELECT
            gen_random_uuid(),
            nextval('identification_code_seq'),
            eligible.employee_code,
            eligible.job_code,
            'UAN',
            eligible.id_number,
            FALSE,
            eligible.rn > 1,
            eligible.created_by,
            COALESCE(eligible.crdate_time, NOW())
        FROM eligible
        WHERE NOT EXISTS (
            SELECT 1
            FROM nc_identification AS existing
            WHERE existing.job_code = eligible.job_code
              AND existing.id_type = 'UAN'
              AND existing.deleted IS NOT TRUE
        )
        """,
        pattern=_UAN,
    )


def _report_and_mark(table, partition_columns, group_key_sql):
    _require_column(table, "deleted")
    _require_column(table, "tid")
    _require_column(table, "crdate_time")
    _require_column(table, "job_code")
    _require_column(table, "employee_code")
    quoted_table = _quote(table)
    partition = ", ".join(_quote(column) for column in partition_columns)
    rows = _execute(
        f"""
        WITH ranked AS (
            SELECT
                {_quote("tid")} AS tid,
                {_quote("employee_code")} AS employee_code,
                {_quote("job_code")} AS job_code,
                {group_key_sql} AS group_key,
                {_quote("crdate_time")} AS crdate_time,
                row_number() OVER (
                    PARTITION BY {partition}
                    ORDER BY {_RANK}
                ) AS rn,
                count(*) OVER (PARTITION BY {partition}) AS group_size
            FROM {quoted_table}
            WHERE {_ACTIVE}
        )
        SELECT
            employee_code,
            job_code,
            group_key,
            tid,
            crdate_time,
            CASE WHEN rn = 1 THEN 'keep_active' ELSE 'mark_deleted' END AS action
        FROM ranked
        WHERE group_size > 1
        ORDER BY employee_code, job_code, group_key, rn, tid
        """
    ).mappings().all()
    print(
        f"personal-information dedupe: table={table} affected_rows={len(rows)}",
        file=sys.stderr,
    )
    for row in rows:
        print(
            "personal-information dedupe: "
            f"table={table} employee_code={row['employee_code']} "
            f"job_code={row['job_code']} group={row['group_key']} "
            f"tid={row['tid']} action={row['action']} "
            f"crdate_time={row['crdate_time']}",
            file=sys.stderr,
        )
    _execute(
        f"""
        WITH ranked AS (
            SELECT
                {_quote("tid")} AS tid,
                row_number() OVER (
                    PARTITION BY {partition}
                    ORDER BY {_RANK}
                ) AS rn
            FROM {quoted_table}
            WHERE {_ACTIVE}
        )
        UPDATE {quoted_table} AS target
        SET deleted = TRUE
        FROM ranked
        WHERE target.{_quote("tid")} = ranked.tid
          AND ranked.rn > 1
        """
    )


def _index_definition(name):
    return _execute(
        """
        SELECT pg_get_indexdef(index_row.oid)
        FROM pg_class AS index_row
        JOIN pg_namespace AS namespace
          ON namespace.oid = index_row.relnamespace
        WHERE index_row.relkind = 'i'
          AND index_row.relname = :name
          AND namespace.nspname = current_schema()
        """,
        name=name,
    ).scalar()


def _ensure_partial_unique_index(name, table, statement, fragments):
    _require_table(table)
    definition = _index_definition(name)
    if definition is None:
        _execute(statement)
        definition = _index_definition(name)
    if definition is None:
        _fail(f"partial unique index {name} was not created on {table}.")
    normalized = " ".join(definition.lower().split())
    missing = [fragment for fragment in fragments if fragment.lower() not in normalized]
    if missing or "unique" not in normalized:
        _fail(
            f"index {name} on {table} does not match the required partial "
            f"unique index. Found: {definition}"
        )


def _dedupe_and_index():
    _report_and_mark("nc_contact_details", ("job_code",), "''")
    _report_and_mark("nc_bank_details", ("job_code",), "''")
    _report_and_mark("nc_online_presence", ("job_code",), "''")
    _report_and_mark("nc_identification", ("job_code", "id_type"), '"id_type"')
    indexes = (
        (
            "uq_contact_active_job",
            "nc_contact_details",
            """
            CREATE UNIQUE INDEX uq_contact_active_job
            ON nc_contact_details (job_code)
            WHERE deleted IS NOT TRUE
            """,
            ("nc_contact_details", "job_code", "deleted IS NOT TRUE"),
        ),
        (
            "uq_bank_active_job",
            "nc_bank_details",
            """
            CREATE UNIQUE INDEX uq_bank_active_job
            ON nc_bank_details (job_code)
            WHERE deleted IS NOT TRUE
            """,
            ("nc_bank_details", "job_code", "deleted IS NOT TRUE"),
        ),
        (
            "uq_online_active_job",
            "nc_online_presence",
            """
            CREATE UNIQUE INDEX uq_online_active_job
            ON nc_online_presence (job_code)
            WHERE deleted IS NOT TRUE
            """,
            ("nc_online_presence", "job_code", "deleted IS NOT TRUE"),
        ),
        (
            "uq_identification_active_type",
            "nc_identification",
            """
            CREATE UNIQUE INDEX uq_identification_active_type
            ON nc_identification (job_code, id_type)
            WHERE deleted IS NOT TRUE
            """,
            ("nc_identification", "job_code", "id_type", "deleted IS NOT TRUE"),
        ),
        (
            "uq_emergency_primary",
            "nc_emergency_contact",
            """
            CREATE UNIQUE INDEX uq_emergency_primary
            ON nc_emergency_contact (job_code)
            WHERE is_primary IS TRUE AND deleted IS NOT TRUE
            """,
            (
                "nc_emergency_contact",
                "job_code",
                "is_primary IS TRUE",
                "deleted IS NOT TRUE",
            ),
        ),
    )
    for name, table, statement, fragments in indexes:
        _ensure_partial_unique_index(name, table, statement, fragments)


def _refuse_irreversible_rows():
    for table, reason in _IRREVERSIBLE_TABLES:
        if not _has_table(table):
            continue
        count = _execute(f"SELECT COUNT(*) FROM {_quote(table)}").scalar()
        if count:
            _fail_downgrade(
                f"{table} contains {count} row(s); {reason}. Export those "
                "rows and remove them, then run the downgrade again."
            )


def _refuse_new_column_data():
    for table, columns, predicate, reason in _COLUMN_GUARDS:
        _require_table(table)
        for column in columns:
            _require_column(table, column)
        count = _execute(
            f"SELECT COUNT(*) FROM {_quote(table)} WHERE {predicate}"
        ).scalar()
        if count:
            _fail_downgrade(
                f"{table} has {count} row(s) that {reason}. Export the "
                "affected rows and clear those values, then run the downgrade again."
            )


def _restore_or_refuse_emergency_contacts():
    if not _has_table("nc_emergency_contact"):
        return
    for column in (
        "emergency_contact_name",
        "emergency_contact_relationship",
        "emergency_contact_number",
        "job_code",
        "tid",
        "crdate_time",
    ):
        _require_column("nc_contact_details", column)
    _execute(
        """
        DO $$
        DECLARE
            unpacked integer;
        BEGIN
            WITH unplaced AS (
                SELECT
                    emergency.job_code,
                    emergency.contact_name,
                    emergency.relationship,
                    emergency.phone,
                    row_number() OVER (
                        PARTITION BY emergency.job_code
                        ORDER BY emergency.crdate_time DESC NULLS LAST,
                                 emergency.tid DESC
                    ) AS rn
                FROM nc_emergency_contact AS emergency
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM nc_contact_details AS contact
                    WHERE contact.job_code = emergency.job_code
                      AND btrim(COALESCE(contact.emergency_contact_name, ''))
                          = emergency.contact_name
                      AND btrim(COALESCE(contact.emergency_contact_number, ''))
                          = emergency.phone
                      AND COALESCE(
                            NULLIF(btrim(contact.emergency_contact_relationship), ''),
                            'Other'
                          ) = emergency.relationship
                )
            ),
            slots AS (
                SELECT
                    contact.tid,
                    contact.job_code,
                    row_number() OVER (
                        PARTITION BY contact.job_code
                        ORDER BY contact.crdate_time DESC NULLS LAST, contact.tid DESC
                    ) AS rn
                FROM nc_contact_details AS contact
                WHERE btrim(COALESCE(contact.emergency_contact_name, '')) = ''
                  AND btrim(COALESCE(contact.emergency_contact_number, '')) = ''
            )
            UPDATE nc_contact_details AS contact
            SET emergency_contact_name = unplaced.contact_name,
                emergency_contact_relationship = unplaced.relationship,
                emergency_contact_number = unplaced.phone
            FROM unplaced
            JOIN slots
              ON slots.job_code = unplaced.job_code
             AND slots.rn = unplaced.rn
            WHERE contact.tid = slots.tid
              AND length(unplaced.contact_name) <= 50
              AND length(unplaced.relationship) <= 50
              AND length(unplaced.phone) <= 14;

            SELECT COUNT(*) INTO unpacked
            FROM nc_emergency_contact AS emergency
            WHERE NOT EXISTS (
                SELECT 1
                FROM nc_contact_details AS contact
                WHERE contact.job_code = emergency.job_code
                  AND btrim(COALESCE(contact.emergency_contact_name, ''))
                      = emergency.contact_name
                  AND btrim(COALESCE(contact.emergency_contact_number, ''))
                      = emergency.phone
                  AND COALESCE(
                        NULLIF(btrim(contact.emergency_contact_relationship), ''),
                        'Other'
                      ) = emergency.relationship
            );
            IF unpacked > 0 THEN
                RAISE EXCEPTION USING MESSAGE =
                    'Refusing to downgrade revision b7e3c1a09f21: '
                    || unpacked::text
                    || ' nc_emergency_contact row(s) cannot be stored in the legacy emergency-contact columns. Each nc_contact_details row holds one contact; name and relationship are limited to 50 characters and phone to 14 characters. Export nc_emergency_contact, remove the rows that do not fit, and run the downgrade again.';
            END IF;
        END $$
        """
    )


def _drop_added_columns():
    for table, columns, _predicate, _reason in _COLUMN_GUARDS:
        for column in columns:
            actual = _require_column(table, column)
            op.drop_column(table, actual)


def downgrade():
    _require_base_schema()
    _require_sequences(
        _INITIAL_SEQUENCES,
        "Downgrade will not recreate sequences owned by the initial schema.",
        downgrade=True,
    )
    before_shared_sequence = _shared_sequence_state()
    _refuse_irreversible_rows()
    _refuse_new_column_data()
    _restore_or_refuse_emergency_contacts()

    for name in (
        "uq_emergency_primary",
        "uq_identification_active_type",
        "uq_online_active_job",
        "uq_bank_active_job",
        "uq_contact_active_job",
    ):
        _execute(f"DROP INDEX IF EXISTS {_quote(name)}")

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
        _drop_sequence(sequence)

    _rename_back("nc_online_presence", "LinkedIn_Profile", "linkedin_url")
    _rename_back("nc_online_presence", "GitHub", "github_url")
    _rename_back("nc_online_presence", "PortfolioWebsite", "portfolio_url")
    _rename_back("nc_online_presence", "PersonalBlog", "blog_url")
    _drop_added_columns()

    _drop_default("nc_employee_details", "employee_code")
    _drop_default("nc_contact_details", "tcode")
    _drop_default("nc_bank_details", "tcode")
    _drop_sequence("employee_code_seq")
    _drop_sequence("contact_code_seq")
    _drop_sequence("bank_code_seq")
    _detach_existing_sequence("nc_identification", "tcode", "identification_code_seq")
    _detach_existing_sequence("nc_online_presence", "tcode", "online_code_seq")
    _detach_existing_sequence("nc_family_details", "tcode", "family_code_seq")

    _require_sequences(
        _INITIAL_SEQUENCES,
        "Downgrade removed a sequence that belongs to revision 6653aefa3eac.",
        downgrade=True,
    )
    unexpected = [name for name in _NEW_SEQUENCES if _sequence_exists(name)]
    if unexpected:
        _fail_downgrade(
            f"new sequence(s) still exist: {', '.join(unexpected)}."
        )
    _assert_shared_sequence_unchanged(before_shared_sequence, downgrade=True)
