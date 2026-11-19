"""Employee-details migration behavior on nucleus_alembic_scratch.

PostgreSQL tests use ``TEST_DATABASE_URL`` only, and only when that URL names
``nucleus_alembic_scratch``. They create and drop the schema
``employee_details_migration_it``. They do not read ``DATABASE_URL`` and they
do not migrate the configured Nucleus database.
"""
import importlib.util
import os
import re
import uuid
from datetime import datetime, timezone

import pytest
from alembic import command
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from tests.conftest import SCRATCH_DATABASE_NAME, scratch_database_url

SCHEMA = "employee_details_migration_it"
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MIGRATION_PATH = os.path.join(
    ROOT, "alembic", "versions", "b7e3c1a09f21_personal_information.py",
)
REPORT_PATH = os.path.join(
    ROOT, "scripts", "report_personal_information_duplicates.sql",
)
INITIAL = "6653aefa3eac"
PERSONAL = "b7e3c1a09f21"
LOW_TID = uuid.UUID("00000000-0000-4000-8000-000000000001")
HIGH_TID = uuid.UUID("ffffffff-ffff-4fff-bfff-ffffffffffff")
EARLIER = datetime(2024, 1, 1, tzinfo=timezone.utc)
LATER = datetime(2024, 6, 1, tzinfo=timezone.utc)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "personal_information_revision",
        MIGRATION_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


personal = _load_migration()


def _error_text(exc):
    parts = []
    current = exc
    seen = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(str(current))
        current = current.__cause__ or current.__context__
    return "\n".join(parts)


def _require_scratch(connection):
    current = connection.execute(text("SELECT current_database()")).scalar_one()
    if current != SCRATCH_DATABASE_NAME:
        pytest.fail(
            "PostgreSQL connection is not nucleus_alembic_scratch. "
            f"Refusing database {current!r}.",
            pytrace=False,
        )


def _schema_object_counts(connection):
    rows = connection.execute(text(
        """
        SELECT namespace.nspname, COUNT(*)
        FROM pg_class AS object_row
        JOIN pg_namespace AS namespace
          ON namespace.oid = object_row.relnamespace
        WHERE namespace.nspname NOT LIKE 'pg_%'
          AND namespace.nspname <> 'information_schema'
          AND object_row.relkind IN ('r', 'S', 'i', 'v', 'm')
        GROUP BY namespace.nspname
        """
    )).all()
    return {name: count for name, count in rows}


def _require_test_schema(connection):
    _require_scratch(connection)
    connection.execute(text(f"SET search_path TO {SCHEMA}"))
    current = connection.execute(text("SELECT current_schema()")).scalar_one()
    if current != SCHEMA:
        pytest.fail(
            f"Test search_path is {current!r}; expected {SCHEMA}.",
            pytrace=False,
        )


@pytest.fixture
def migration_database():
    url = scratch_database_url()
    admin = create_engine(url)
    engine = None
    original_counts = None
    remaining = None
    created_schema = False

    try:
        with admin.begin() as connection:
            _require_scratch(connection)

            existing = connection.execute(
                text(
                    "SELECT schema_name FROM information_schema.schemata "
                    "WHERE schema_name = :schema"
                ),
                {"schema": SCHEMA},
            ).scalar_one_or_none()

            if existing is not None:
                pytest.fail(
                    f"Schema {SCHEMA!r} already exists in the scratch database. "
                    "Refusing to modify or delete it.",
                    pytrace=False,
                )

            original_counts = _schema_object_counts(connection)
            connection.execute(text(f"CREATE SCHEMA {SCHEMA}"))
            created_schema = True

        engine = create_engine(
            url,
            connect_args={"options": f"-csearch_path={SCHEMA}"},
        )
        with engine.connect() as connection:
            _require_test_schema(connection)

        yield engine

    finally:
        if engine is not None:
            engine.dispose()

        try:
            with admin.begin() as connection:
                _require_scratch(connection)

                if created_schema:
                    connection.execute(text("SET search_path TO public"))
                    connection.execute(
                        text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
                    )

                if original_counts is not None:
                    remaining = _schema_object_counts(connection)
        finally:
            admin.dispose()

        if (
            original_counts is not None
            and remaining is not None
            and remaining != original_counts
        ):
            pytest.fail(
                "Scratch database objects changed outside "
                f"{SCHEMA}. Before={original_counts!r} after={remaining!r}.",
                pytrace=False,
            )

def _migrate(engine, revision, *, downgrade=False):
    config = Config(os.path.join(ROOT, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    with engine.begin() as connection:
        _require_test_schema(connection)
        config.attributes["connection"] = connection
        if downgrade:
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)
        if not downgrade or revision != INITIAL:
            located = connection.execute(text(
                """
                SELECT namespace.nspname
                FROM pg_class AS table_row
                JOIN pg_namespace AS namespace
                  ON namespace.oid = table_row.relnamespace
                WHERE table_row.relname = 'alembic_version'
                  AND namespace.nspname = current_schema()
                """
            )).scalar_one()
            if located != SCHEMA:
                pytest.fail(
                    f"alembic_version was created in {located!r}, not {SCHEMA}.",
                    pytrace=False,
                )


def _version(connection):
    return connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


def _has_table(connection, table):
    return connection.execute(text(
        """
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = current_schema()
          AND table_name = :table
        """
    ), {"table": table}).scalar() is not None


def _column_default(connection, table, column):
    return connection.execute(text(
        """
        SELECT column_default
        FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = :table
          AND column_name = :column
        """
    ), {"table": table, "column": column}).scalar()


def _sequence_state(connection, name):
    if _IDENT.fullmatch(name) is None:
        raise AssertionError(f"unsafe sequence name {name!r}")
    last_value, is_called = connection.execute(
        text(f'SELECT last_value, is_called FROM "{name}"')
    ).one()
    return int(last_value), bool(is_called)


def _next_sequence(connection, name):
    if _IDENT.fullmatch(name) is None:
        raise AssertionError(f"unsafe sequence name {name!r}")
    return int(connection.execute(text(f"SELECT nextval('{name}')")).scalar_one())


def _person(connection, employee_code):
    user_id = uuid.uuid4()
    job_code = uuid.uuid4()
    connection.execute(text(
        """
        INSERT INTO nc_user (user_code, user_id, "accessLevel")
        VALUES (:user_code, :user_id, 1)
        """
    ), {"user_code": employee_code, "user_id": user_id})
    connection.execute(text(
        """
        INSERT INTO nc_employee_details (
            job_code, employee_code, user_id, first_name, gender, marital_status
        ) VALUES (
            :job_code, :employee_code, :user_id, 'Ada', 'Female', 'Single'
        )
        """
    ), {
        "job_code": job_code,
        "employee_code": employee_code,
        "user_id": user_id,
    })
    return user_id, job_code


def _rows(connection, statement, **params):
    return connection.execute(text(statement), params).mappings().all()


def test_revision_identity_and_safety_text_stay_stable():
    source = open(MIGRATION_PATH, encoding="utf-8").read()
    report = open(REPORT_PATH, encoding="utf-8").read()
    assert personal.revision == PERSONAL
    assert personal.down_revision == INITIAL
    assert "DISTINCT ON" not in source.upper()
    assert "crdate_time DESC NULLS LAST, tid DESC" in source
    assert "crdate_time DESC NULLS LAST, tid DESC" in report
    assert "deleted IS NOT TRUE" in source
    assert "deleted IS NOT TRUE" in report
    for column in (
        "emergency_contact_name",
        "emergency_contact_relationship",
        "emergency_contact_number",
    ):
        assert f'drop_column("nc_contact_details", "{column}")' not in source
    assert re.search(r"nextval\(\s*['\"]user_code_seq['\"]", source) is None
    assert re.search(r"setval\(\s*['\"]user_code_seq['\"]", source) is None
    for word in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE"):
        assert re.search(rf"(?im)^(?!\s*--).*\b{word}\b", report) is None

    compiled = str(text(personal._normalized("pan_number")).compile(
        dialect=postgresql.dialect(),
    ))
    assert "[[:space:]]" in compiled


def test_missing_base_table_fails_before_creating_objects(migration_database):
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            with pytest.raises(RuntimeError, match="required table nc_user"):
                personal.upgrade()
        assert _has_table(connection, "nc_emergency_contact") is False
        assert _has_table(connection, "nc_user") is False


def test_missing_required_column_fails_and_rolls_back(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        connection.execute(text(
            "ALTER TABLE nc_employee_details DROP COLUMN blood_group"
        ))
    with pytest.raises(Exception) as caught:
        _migrate(migration_database, PERSONAL)
    assert "nc_employee_details.blood_group" in _error_text(caught.value)
    with migration_database.connect() as connection:
        _require_test_schema(connection)
        assert _version(connection) == INITIAL
        assert _has_table(connection, "nc_emergency_contact") is False


def test_missing_user_code_sequence_is_not_recreated(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        connection.execute(text("DROP SEQUENCE user_code_seq"))
    with pytest.raises(Exception) as caught:
        _migrate(migration_database, PERSONAL)
    message = _error_text(caught.value)
    assert "user_code_seq" in message
    assert "will not recreate" in message
    with migration_database.connect() as connection:
        _require_test_schema(connection)
        assert _version(connection) == INITIAL
        assert connection.execute(
            text("SELECT to_regclass('user_code_seq')")
        ).scalar_one() is None
        assert _has_table(connection, "nc_emergency_contact") is False


def test_emergency_backfill_keeps_every_eligible_contact(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        created_by, job_code = _person(connection, 10)
        _, other_job = _person(connection, 11)
        contacts = (
            (uuid.uuid4(), 1, False, EARLIER, "Priya", " Sister ", "9000000001"),
            (uuid.uuid4(), 2, None, LATER, "Ravi", None, "9000000002"),
            (uuid.uuid4(), 3, True, LATER, "Old", "Friend", "9000000003"),
            (uuid.uuid4(), 4, False, LATER, "   ", "Friend", "9000000004"),
            (uuid.uuid4(), 5, False, LATER, "NoPhone", "Friend", "   "),
        )
        for tid, tcode, deleted, stamp, name, relationship, phone in contacts:
            connection.execute(text(
                """
                INSERT INTO nc_contact_details (
                    tid, tcode, employee_code, job_code, deleted, crdate_time,
                    emergency_contact_name, emergency_contact_relationship,
                    emergency_contact_number, created_by
                ) VALUES (
                    :tid, :tcode, 10, :job_code, :deleted, :stamp,
                    :name, :relationship, :phone, :created_by
                )
                """
            ), {
                "tid": tid,
                "tcode": tcode,
                "job_code": job_code,
                "deleted": deleted,
                "stamp": stamp,
                "name": name,
                "relationship": relationship,
                "phone": phone,
                "created_by": created_by,
            })
        connection.execute(text(
            """
            INSERT INTO nc_contact_details (
                tid, tcode, employee_code, job_code, deleted,
                emergency_contact_name, emergency_contact_relationship,
                emergency_contact_number
            ) VALUES (
                :tid, 6, 11, :job_code, TRUE, 'Hidden', 'Friend', '9000000005'
            )
            """
        ), {"tid": uuid.uuid4(), "job_code": other_job})

    _migrate(migration_database, PERSONAL)

    with migration_database.connect() as connection:
        _require_test_schema(connection)
        copied = _rows(
            connection,
            """
            SELECT contact_name, relationship, phone, is_primary, employee_code,
                   job_code, created_by, crdate_time
            FROM nc_emergency_contact
            WHERE job_code = :job_code
            ORDER BY contact_name
            """,
            job_code=job_code,
        )
        assert [(row["contact_name"], row["relationship"], row["phone"]) for row in copied] == [
            ("Priya", "Sister", "9000000001"),
            ("Ravi", "Other", "9000000002"),
        ]
        by_name = {row["contact_name"]: row for row in copied}
        assert by_name["Ravi"]["is_primary"] is True
        assert by_name["Priya"]["is_primary"] is False
        assert by_name["Priya"]["employee_code"] == 10
        assert by_name["Priya"]["created_by"] == created_by
        assert by_name["Priya"]["crdate_time"] == EARLIER
        assert by_name["Ravi"]["crdate_time"] == LATER
        legacy = _rows(
            connection,
            """
            SELECT emergency_contact_name, emergency_contact_relationship,
                   emergency_contact_number, deleted
            FROM nc_contact_details
            WHERE job_code = :job_code
            ORDER BY tcode
            """,
            job_code=job_code,
        )
        assert [row["emergency_contact_name"] for row in legacy] == [
            "Priya", "Ravi", "Old", "   ", "NoPhone",
        ]
        assert legacy[0]["emergency_contact_relationship"] == " Sister "
        assert legacy[2]["deleted"] is True
        assert connection.execute(text(
            "SELECT COUNT(*) FROM nc_emergency_contact WHERE job_code = :job_code"
        ), {"job_code": other_job}).scalar_one() == 0

    with migration_database.begin() as connection:
        _require_test_schema(connection)
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            personal._backfill_emergency()
            personal._backfill_emergency()
    with migration_database.connect() as connection:
        _require_test_schema(connection)
        assert connection.execute(text(
            "SELECT COUNT(*) FROM nc_emergency_contact WHERE job_code = :job_code"
        ), {"job_code": job_code}).scalar_one() == 2
        assert connection.execute(text(
            """
            SELECT COUNT(*) FROM nc_emergency_contact
            WHERE job_code = :job_code AND is_primary IS TRUE
            """
        ), {"job_code": job_code}).scalar_one() == 1


def test_pan_and_uan_backfill_does_not_overwrite_or_invent_values(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        valid_user, valid_job = _person(connection, 10)
        _, protected_job = _person(connection, 20)
        _, null_job = _person(connection, 30)
        _, blank_job = _person(connection, 40)
        _, invalid_job = _person(connection, 50)
        _, tie_job = _person(connection, 60)
        banks = (
            (uuid.uuid4(), 1, 10, valid_job, "abcde1234f", "123456789012", LATER),
            (uuid.uuid4(), 2, 20, protected_job, "AAAAA1111A", "222222222222", LATER),
            (uuid.uuid4(), 3, 30, null_job, None, None, LATER),
            (uuid.uuid4(), 4, 40, blank_job, "   ", "   ", LATER),
            (uuid.uuid4(), 5, 50, invalid_job, "NOTAPAN", "12345", LATER),
            (HIGH_TID, 6, 60, tie_job, "ABCDE1234F", None, EARLIER),
            (LOW_TID, 7, 60, tie_job, "BBBBB9999B", None, EARLIER),
        )
        for tid, tcode, employee_code, job_code, pan, uan, stamp in banks:
            connection.execute(text(
                """
                INSERT INTO nc_bank_details (
                    tid, tcode, employee_code, job_code, pan_number, uan_number,
                    created_by, crdate_time
                ) VALUES (
                    :tid, :tcode, :employee_code, :job_code, :pan, :uan,
                    :created_by, :stamp
                )
                """
            ), {
                "tid": tid,
                "tcode": tcode,
                "employee_code": employee_code,
                "job_code": job_code,
                "pan": pan,
                "uan": uan,
                "created_by": valid_user,
                "stamp": stamp,
            })
        connection.execute(text(
            """
            INSERT INTO nc_identification (
                tid, tcode, employee_code, job_code, id_type, id_number, deleted,
                crdate_time
            ) VALUES
                (:pan_tid, 50, 20, :job_code, 'PAN', 'ZZZZZ9999Z', NULL, :stamp),
                (:uan_tid, 51, 20, :job_code, 'UAN', '111111111111', NULL, :stamp)
            """
        ), {
            "pan_tid": uuid.uuid4(),
            "uan_tid": uuid.uuid4(),
            "job_code": protected_job,
            "stamp": EARLIER,
        })

    _migrate(migration_database, PERSONAL)

    with migration_database.connect() as connection:
        _require_test_schema(connection)
        valid = _rows(
            connection,
            """
            SELECT id_type, id_number, deleted, created_by
            FROM nc_identification
            WHERE job_code = :job_code
            ORDER BY id_type
            """,
            job_code=valid_job,
        )
        assert [(row["id_type"], row["id_number"], row["deleted"]) for row in valid] == [
            ("PAN", "ABCDE1234F", False),
            ("UAN", "123456789012", False),
        ]
        assert valid[0]["created_by"] == valid_user
        protected = _rows(
            connection,
            """
            SELECT id_type, id_number, deleted
            FROM nc_identification
            WHERE job_code = :job_code
            ORDER BY id_type, tcode
            """,
            job_code=protected_job,
        )
        assert [(row["id_type"], row["id_number"], row["deleted"]) for row in protected] == [
            ("PAN", "ZZZZZ9999Z", None),
            ("UAN", "111111111111", None),
        ]
        for job_code in (null_job, blank_job, invalid_job):
            assert connection.execute(text(
                "SELECT COUNT(*) FROM nc_identification WHERE job_code = :job_code"
            ), {"job_code": job_code}).scalar_one() == 0
        tie = _rows(
            connection,
            """
            SELECT id_number, deleted
            FROM nc_identification
            WHERE job_code = :job_code AND id_type = 'PAN'
            ORDER BY deleted
            """,
            job_code=tie_job,
        )
        assert [(row["id_number"], row["deleted"]) for row in tie] == [
            ("ABCDE1234F", False),
            ("BBBBB9999B", True),
        ]
        banks = _rows(
            connection,
            """
            SELECT tcode, pan_number, uan_number
            FROM nc_bank_details
            ORDER BY tcode
            """
        )
        assert [(row["pan_number"], row["uan_number"]) for row in banks] == [
            ("abcde1234f", "123456789012"),
            ("AAAAA1111A", "222222222222"),
            (None, None),
            ("   ", "   "),
            ("NOTAPAN", "12345"),
            ("ABCDE1234F", None),
            ("BBBBB9999B", None),
        ]
        new_codes = connection.execute(text(
            "SELECT tcode FROM nc_identification WHERE tcode > 51"
        )).scalars().all()
        assert new_codes
        assert min(new_codes) > 51


def test_duplicates_are_preserved_and_partial_indexes_apply(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        _, contact_job = _person(connection, 10)
        _, online_job = _person(connection, 11)
        _, bank_job = _person(connection, 12)
        _, identification_job = _person(connection, 13)
        connection.execute(text(
            """
            INSERT INTO nc_contact_details (
                tid, tcode, employee_code, job_code, deleted, crdate_time
            ) VALUES
                (:low, 1, 10, :job_code, FALSE, :stamp),
                (:high, 2, 10, :job_code, FALSE, :stamp)
            """
        ), {
            "low": LOW_TID,
            "high": HIGH_TID,
            "job_code": contact_job,
            "stamp": EARLIER,
        })
        older_online = uuid.uuid4()
        newer_online = uuid.uuid4()
        connection.execute(text(
            """
            INSERT INTO nc_online_presence (
                tid, tcode, employee_code, job_code, "LinkedIn_Profile",
                deleted, crdate_time
            ) VALUES
                (:older, 1, 11, :job_code, 'https://older.example', NULL, :earlier),
                (:newer, 2, 11, :job_code, 'https://newer.example', FALSE, :later)
            """
        ), {
            "older": older_online,
            "newer": newer_online,
            "job_code": online_job,
            "earlier": EARLIER,
            "later": LATER,
        })
        connection.execute(text(
            """
            INSERT INTO nc_bank_details (
                tid, tcode, employee_code, job_code, "bankName", crdate_time
            ) VALUES
                (:older, 1, 12, :job_code, 'Older Bank', :earlier),
                (:newer, 2, 12, :job_code, 'Newer Bank', :later)
            """
        ), {
            "older": HIGH_TID,
            "newer": LOW_TID,
            "job_code": bank_job,
            "earlier": EARLIER,
            "later": LATER,
        })
        connection.execute(text(
            """
            INSERT INTO nc_identification (
                tid, tcode, employee_code, job_code, id_type, id_number,
                deleted, crdate_time
            ) VALUES
                (:low, 1, 13, :job_code, 'PAN', 'AAAAA1111A', FALSE, :stamp),
                (:high, 2, 13, :job_code, 'PAN', 'BBBBB9999B', NULL, :stamp),
                (:uan, 3, 13, :job_code, 'UAN', '123456789012', FALSE, :stamp)
            """
        ), {
            "low": LOW_TID,
            "high": HIGH_TID,
            "uan": uuid.uuid4(),
            "job_code": identification_job,
            "stamp": EARLIER,
        })
    report_sql = open(REPORT_PATH, encoding="utf-8").read()
    with migration_database.begin() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        current = connection.execute(text("SELECT current_schema()")).scalar_one()
        if current != SCHEMA:
            pytest.fail(
                f"Read-only preview is in schema {current!r}; expected {SCHEMA}.",
                pytrace=False,
            )
        _require_scratch(connection)
        preview = connection.execute(text(report_sql)).mappings().all()
        deleted_before = connection.execute(text(
            "SELECT tid, deleted FROM nc_contact_details ORDER BY tcode"
        )).mappings().all()

    assert {(row["source_table"], row["tid"], row["action"]) for row in preview} >= {
        ("nc_contact_details", LOW_TID, "mark_deleted"),
        ("nc_contact_details", HIGH_TID, "keep_active"),
        ("nc_bank_details", HIGH_TID, "mark_deleted"),
        ("nc_bank_details", LOW_TID, "keep_active"),
        ("nc_online_presence", older_online, "mark_deleted"),
        ("nc_online_presence", newer_online, "keep_active"),
        ("nc_identification", LOW_TID, "mark_deleted"),
        ("nc_identification", HIGH_TID, "keep_active"),
    }
    assert [row["deleted"] for row in deleted_before] == [False, False]

    _migrate(migration_database, PERSONAL)

    with migration_database.connect() as connection:
        _require_test_schema(connection)
        contacts = _rows(
            connection,
            "SELECT tid, deleted FROM nc_contact_details WHERE job_code = :job_code",
            job_code=contact_job,
        )
        assert len(contacts) == 2
        assert {row["tid"] for row in contacts if row["deleted"] is True} == {LOW_TID}
        assert {row["tid"] for row in contacts if row["deleted"] is False} == {HIGH_TID}
        online = _rows(
            connection,
            """
            SELECT tid, deleted, linkedin_url
            FROM nc_online_presence
            WHERE job_code = :job_code
            ORDER BY crdate_time
            """,
            job_code=online_job,
        )
        assert len(online) == 2
        assert online[0]["deleted"] is True
        assert online[0]["linkedin_url"] == "https://older.example"
        assert online[1]["deleted"] is False
        banks = _rows(
            connection,
            """
            SELECT tid, deleted, "bankName"
            FROM nc_bank_details
            WHERE job_code = :job_code
            """,
            job_code=bank_job,
        )
        assert {row["tid"] for row in banks if row["deleted"] is True} == {HIGH_TID}
        assert {row["tid"] for row in banks if row["deleted"] is False} == {LOW_TID}
        assert {row["bankName"] for row in banks} == {"Older Bank", "Newer Bank"}
        identifiers = _rows(
            connection,
            """
            SELECT tid, id_type, id_number, deleted
            FROM nc_identification
            WHERE job_code = :job_code
            """,
            job_code=identification_job,
        )
        assert len(identifiers) == 3
        pan = [row for row in identifiers if row["id_type"] == "PAN"]
        assert {row["tid"] for row in pan if row["deleted"] is True} == {LOW_TID}
        assert next(row["deleted"] for row in pan if row["tid"] == HIGH_TID) is None
        assert [row["id_number"] for row in identifiers if row["id_type"] == "UAN"] == [
            "123456789012",
        ]
        for name, fragment in (
            ("uq_contact_active_job", "deleted IS NOT TRUE"),
            ("uq_bank_active_job", "deleted IS NOT TRUE"),
            ("uq_online_active_job", "deleted IS NOT TRUE"),
            ("uq_identification_active_type", "deleted IS NOT TRUE"),
            ("uq_emergency_primary", "is_primary IS TRUE"),
        ):
            definition = connection.execute(text(
                """
                SELECT pg_get_indexdef(index_row.oid)
                FROM pg_class AS index_row
                JOIN pg_namespace AS namespace
                  ON namespace.oid = index_row.relnamespace
                WHERE index_row.relname = :name
                  AND namespace.nspname = current_schema()
                """
            ), {"name": name}).scalar_one()
            normalized = " ".join(definition.lower().split())
            assert "unique" in normalized
            assert fragment.lower() in normalized

    with pytest.raises(IntegrityError) as caught:
        with migration_database.begin() as connection:
            _require_test_schema(connection)
            connection.execute(text(
                """
                INSERT INTO nc_contact_details (
                    tid, employee_code, job_code, deleted
                ) VALUES (:tid, 10, :job_code, FALSE)
                """
            ), {"tid": uuid.uuid4(), "job_code": contact_job})
    assert "uq_contact_active_job" in _error_text(caught.value)


def test_sequences_stay_above_existing_ids_and_downgrade_restores_them(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        assert _next_sequence(connection, "user_code_seq") == 1
        assert _next_sequence(connection, "user_code_seq") == 2
        assert _sequence_state(connection, "user_code_seq") == (2, True)
        created_by, job_code = _person(connection, 40)
        connection.execute(text(
            """
            INSERT INTO nc_contact_details (
                tid, tcode, employee_code, job_code,
                emergency_contact_name, emergency_contact_relationship,
                emergency_contact_number, created_by
            ) VALUES (
                :tid, 7, 40, :job_code, 'Priya', 'Sister', '9000000001', :created_by
            )
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code, "created_by": created_by})
        connection.execute(text(
            """
            INSERT INTO nc_bank_details (tid, tcode, employee_code, job_code)
            VALUES (:tid, 11, 40, :job_code)
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})
        connection.execute(text(
            """
            INSERT INTO nc_identification (
                tid, tcode, employee_code, job_code, id_type, id_number
            ) VALUES (
                :tid, 15, 40, :job_code, 'AADHAAR', '234567890123'
            )
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})
        connection.execute(text(
            """
            INSERT INTO nc_family_details (
                tid, tcode, employee_code, job_code, full_name
            ) VALUES (:tid, 4, 40, :job_code, 'Parent')
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})
        connection.execute(text(
            """
            INSERT INTO nc_online_presence (
                tid, tcode, employee_code, job_code, "LinkedIn_Profile"
            ) VALUES (:tid, 6, 40, :job_code, 'https://example.test')
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})

    _migrate(migration_database, PERSONAL)

    with migration_database.begin() as connection:
        _require_test_schema(connection)
        assert _sequence_state(connection, "user_code_seq") == (2, True)
        assert _next_sequence(connection, "employee_code_seq") == 41
        assert _next_sequence(connection, "contact_code_seq") == 8
        assert _next_sequence(connection, "bank_code_seq") == 12
        assert _next_sequence(connection, "identification_code_seq") == 16
        assert _next_sequence(connection, "family_code_seq") == 5
        assert _next_sequence(connection, "online_code_seq") == 7
        assert "employee_code_seq" in _column_default(
            connection, "nc_employee_details", "employee_code",
        )
        assert "contact_code_seq" in _column_default(
            connection, "nc_contact_details", "tcode",
        )
        assert "bank_code_seq" in _column_default(
            connection, "nc_bank_details", "tcode",
        )
        assert "identification_code_seq" in _column_default(
            connection, "nc_identification", "tcode",
        )
        user_defaults = connection.execute(text(
            """
            SELECT COUNT(*)
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND column_default LIKE '%user_code_seq%'
            """
        )).scalar_one()
        assert user_defaults == 0
        emergency = connection.execute(text(
            """
            SELECT contact_name, phone
            FROM nc_emergency_contact
            WHERE job_code = :job_code
            """
        ), {"job_code": job_code}).one()
        assert (emergency.contact_name, emergency.phone) == ("Priya", "9000000001")

    _migrate(migration_database, INITIAL, downgrade=True)

    with migration_database.begin() as connection:
        _require_test_schema(connection)
        assert _version(connection) == INITIAL
        assert _has_table(connection, "nc_emergency_contact") is False
        legacy = connection.execute(text(
            """
            SELECT emergency_contact_name, emergency_contact_relationship,
                   emergency_contact_number
            FROM nc_contact_details
            WHERE job_code = :job_code
            """
        ), {"job_code": job_code}).one()
        assert legacy == ("Priya", "Sister", "9000000001")
        for name in ("employee_code_seq", "contact_code_seq", "bank_code_seq"):
            assert connection.execute(
                text("SELECT to_regclass(:name)"),
                {"name": name},
            ).scalar_one() is None
        for name in (
            "user_code_seq",
            "identification_code_seq",
            "online_code_seq",
            "family_code_seq",
        ):
            assert connection.execute(
                text("SELECT to_regclass(:name)"),
                {"name": name},
            ).scalar_one() is not None
        assert _column_default(connection, "nc_employee_details", "employee_code") is None
        assert _column_default(connection, "nc_contact_details", "tcode") is None
        assert _column_default(connection, "nc_bank_details", "tcode") is None
        assert _column_default(connection, "nc_identification", "tcode") is None
        assert _column_default(connection, "nc_online_presence", "tcode") is None
        assert _column_default(connection, "nc_family_details", "tcode") is None
        assert connection.execute(text(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'nc_employee_details'
              AND column_name = 'father_name'
            """
        )).scalar() is None
        assert connection.execute(text(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'nc_online_presence'
              AND column_name = 'LinkedIn_Profile'
            """
        )).scalar() == 1
        assert _sequence_state(connection, "user_code_seq") == (2, True)
        assert _next_sequence(connection, "user_code_seq") == 3


def test_downgrade_refuses_new_tables_and_unstored_emergency_contacts(migration_database):
    _migrate(migration_database, INITIAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        _, job_code = _person(connection, 70)
        connection.execute(text(
            """
            INSERT INTO nc_contact_details (
                tid, tcode, employee_code, job_code,
                emergency_contact_name, emergency_contact_relationship,
                emergency_contact_number
            ) VALUES (
                :tid, 1, 70, :job_code, 'Priya', 'Sister', '9000000001'
            )
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})
    _migrate(migration_database, PERSONAL)
    with migration_database.begin() as connection:
        _require_test_schema(connection)
        connection.execute(text(
            """
            INSERT INTO nc_education (
                tid, tcode, employee_code, job_code, institution, degree, start_year
            ) VALUES (
                :tid, 1, 70, :job_code, 'Example Institute', 'BSc', 2010
            )
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})
    with pytest.raises(Exception) as caught:
        _migrate(migration_database, INITIAL, downgrade=True)
    assert "nc_education" in _error_text(caught.value)
    assert "no equivalent" in _error_text(caught.value)
    with migration_database.connect() as connection:
        _require_test_schema(connection)
        assert _version(connection) == PERSONAL
        assert connection.execute(text("SELECT COUNT(*) FROM nc_education")).scalar_one() == 1

    with migration_database.begin() as connection:
        _require_test_schema(connection)
        connection.execute(text("DELETE FROM nc_education"))
        connection.execute(text(
            """
            INSERT INTO nc_emergency_contact (
                tid, tcode, employee_code, job_code, contact_name, relationship,
                phone, is_primary
            ) VALUES (
                :tid, 100, 70, :job_code, 'Neel', 'Friend', '9000000099', FALSE
            )
            """
        ), {"tid": uuid.uuid4(), "job_code": job_code})
    with pytest.raises(Exception) as caught:
        _migrate(migration_database, INITIAL, downgrade=True)
    assert "nc_emergency_contact" in _error_text(caught.value)
    assert "cannot be stored" in _error_text(caught.value)
    with migration_database.connect() as connection:
        _require_test_schema(connection)
        assert _version(connection) == PERSONAL
        assert connection.execute(text(
            "SELECT COUNT(*) FROM nc_emergency_contact WHERE job_code = :job_code"
        ), {"job_code": job_code}).scalar_one() == 2
        legacy = connection.execute(text(
            """
            SELECT emergency_contact_name, emergency_contact_number
            FROM nc_contact_details
            WHERE job_code = :job_code
            """
        ), {"job_code": job_code}).one()
        assert legacy == ("Priya", "9000000001")
