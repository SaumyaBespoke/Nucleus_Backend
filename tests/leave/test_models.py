"""Metadata and mapper checks for the new leave models.

These tests import the new modules and the existing user and employee
models. They do not import ``models.leaves`` in this process, and they do
not open a database connection. Registration through that module is checked
in a fresh interpreter.
"""

import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, Date, DateTime, Float, Numeric, String, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

import models.employeeDetails  # noqa: F401
import models.leave_balance
import models.leave_ledger
import models.leave_notification
import models.leave_policy
import models.leave_request
import models.user  # noqa: F401
from database import Base
from models.employeeDetails import nc_EmployeeDetails
from models.leave_balance import nc_leave_balance, nc_leave_balance_bucket
from models.leave_ledger import nc_leave_allocation, nc_leave_transaction
from models.leave_notification import nc_leave_outbox, nc_notification
from models.leave_policy import nc_company_holiday, nc_leave_policy, nc_leave_type
from models.leave_request import (
    nc_leave_cancellation,
    nc_leave_cancellation_day,
    nc_leave_request,
    nc_leave_request_action,
    nc_leave_request_day,
)
from models.user import nc_user

LEAVE_TABLES = (
    "nc_leave_policy",
    "nc_leave_type",
    "nc_company_holiday",
    "nc_leave_balance",
    "nc_leave_balance_bucket",
    "nc_leave_request",
    "nc_leave_request_day",
    "nc_leave_allocation",
    "nc_leave_request_action",
    "nc_leave_cancellation",
    "nc_leave_cancellation_day",
    "nc_leave_transaction",
    "nc_leave_outbox",
    "nc_notification",
)

ROOT = Path(__file__).resolve().parents[2]
DIALECT = postgresql.dialect()


def _table(name: str):
    return Base.metadata.tables[name]


def _check_sql(name: str) -> str:
    return " ".join(str(item.sqltext) for item in _table(name).constraints if item.name and item.name.startswith("ck_"))


def _index(name: str, index_name: str):
    indexes = [item for item in _table(name).indexes if item.name == index_name]
    assert len(indexes) == 1
    return indexes[0]


def _where_sql(index) -> str:
    clause = index.dialect_options["postgresql"]["where"]
    assert clause is not None
    return str(clause)


@pytest.fixture(scope="module", autouse=True)
def configured_mappers():
    configure_mappers()


def test_fourteen_leave_tables_are_registered_once():
    names = [name for name in Base.metadata.tables if name in LEAVE_TABLES]
    assert set(names) == set(LEAVE_TABLES)
    assert len(names) == len(LEAVE_TABLES) == 14


def test_new_balance_and_request_are_not_the_legacy_shapes():
    balance = _table("nc_leave_balance")
    request = _table("nc_leave_request")
    assert "leave_balance_id" in balance.c
    assert "leave_balance_code" not in balance.c
    assert "leave_per_year" not in balance.c
    assert isinstance(balance.c.credited_quantity.type, Numeric)
    assert "leave_request_code" in request.c
    assert "approvedBy" not in request.c
    assert "leave_count" not in request.c
    assert isinstance(request.c.total_quantity.type, Numeric)


def test_primary_keys_are_application_uuids():
    for table_name in LEAVE_TABLES:
        primary_key = list(_table(table_name).primary_key.columns)
        assert len(primary_key) == 1
        column = primary_key[0]
        assert isinstance(column.type, PGUUID)
        assert column.type.as_uuid is True
        assert column.nullable is False
        assert column.server_default is None
        assert column.default.is_callable is True
        generated = column.default.arg(None)
        assert isinstance(generated, uuid.UUID)


def test_quantities_are_numeric_and_dates_are_not_timestamps():
    numeric_columns = {
        "nc_leave_type": ("annual_entitlement", "carry_forward_cap"),
        "nc_leave_balance": (
            "credited_quantity",
            "reserved_quantity",
            "used_quantity",
            "expired_quantity",
            "transferred_quantity",
            "written_off_quantity",
            "carried_in_quantity",
            "available_quantity",
        ),
        "nc_leave_balance_bucket": (
            "original_quantity",
            "reserved_quantity",
            "used_quantity",
            "expired_quantity",
            "transferred_quantity",
            "written_off_quantity",
            "available_quantity",
            "applied_cap_quantity",
        ),
        "nc_leave_request": ("total_quantity",),
        "nc_leave_request_day": ("quantity",),
        "nc_leave_allocation": ("quantity",),
        "nc_leave_cancellation_day": ("quantity",),
        "nc_leave_transaction": (
            "credited_delta",
            "reserved_delta",
            "used_delta",
            "expired_delta",
            "transferred_delta",
            "written_off_delta",
        ),
    }
    for table_name, columns in numeric_columns.items():
        for column_name in columns:
            column = _table(table_name).c[column_name]
            assert isinstance(column.type, Numeric)
            assert not isinstance(column.type, Float)
            assert column.type.precision == 8
            assert column.type.scale == 4

    for table_name, column_name in (
        ("nc_leave_policy", "effective_from"),
        ("nc_company_holiday", "holiday_date"),
        ("nc_leave_balance_bucket", "credit_date"),
        ("nc_leave_request", "start_date"),
        ("nc_leave_request_day", "leave_date"),
    ):
        column = _table(table_name).c[column_name]
        assert isinstance(column.type, Date)
        assert not isinstance(column.type, DateTime)


def test_audit_clocks_are_timezone_aware_and_json_columns_are_jsonb():
    for table_name in (
        "nc_leave_policy",
        "nc_company_holiday",
        "nc_leave_balance_bucket",
        "nc_leave_request_day",
        "nc_leave_allocation",
        "nc_leave_request_action",
        "nc_leave_cancellation",
        "nc_leave_cancellation_day",
        "nc_leave_transaction",
        "nc_leave_outbox",
        "nc_notification",
    ):
        column = _table(table_name).c.created_at
        assert isinstance(column.type, DateTime)
        assert column.type.timezone is True
        assert column.nullable is False

    submitted = _table("nc_leave_request").c.submitted_at
    assert isinstance(submitted.type, DateTime)
    assert submitted.type.timezone is True
    assert "created_at" not in _table("nc_leave_request").c

    updated = _table("nc_leave_balance").c.updated_at
    assert isinstance(updated.type, DateTime)
    assert updated.type.timezone is True
    assert isinstance(_table("nc_leave_policy").c.expiry_notice_lead_days.type, JSONB)
    assert isinstance(_table("nc_leave_outbox").c.payload.type, JSONB)


def test_append_only_tables_have_no_update_timestamp():
    for table_name in (
        "nc_leave_allocation",
        "nc_leave_transaction",
        "nc_leave_request_action",
        "nc_leave_cancellation",
        "nc_leave_cancellation_day",
    ):
        assert "updated_at" not in _table(table_name).c


def test_notification_has_no_delivery_retry_columns():
    columns = set(_table("nc_notification").c.keys())
    assert "read_at" in columns
    for name in (
        "attempt_count",
        "email_status",
        "email_attempt_count",
        "last_error",
        "next_retry_at",
        "status",
    ):
        assert name not in columns


def test_foreign_keys_use_no_action_and_the_approved_targets():
    expected = {
        ("nc_leave_policy", "created_by"): "nc_user.user_id",
        ("nc_leave_type", "leave_policy_id"): "nc_leave_policy.leave_policy_id",
        ("nc_company_holiday", "supersedes_holiday_id"): "nc_company_holiday.holiday_id",
        ("nc_company_holiday", "superseded_by"): "nc_user.user_id",
        ("nc_company_holiday", "created_by"): "nc_user.user_id",
        ("nc_leave_balance", "job_code"): "nc_employee_details.job_code",
        ("nc_leave_balance", "leave_type_id"): "nc_leave_type.leave_type_id",
        ("nc_leave_balance_bucket", "leave_balance_id"): "nc_leave_balance.leave_balance_id",
        ("nc_leave_balance_bucket", "job_code"): "nc_employee_details.job_code",
        ("nc_leave_balance_bucket", "leave_type_id"): "nc_leave_type.leave_type_id",
        ("nc_leave_balance_bucket", "source_bucket_id"): "nc_leave_balance_bucket.leave_balance_bucket_id",
        ("nc_leave_request", "job_code"): "nc_employee_details.job_code",
        ("nc_leave_request", "leave_policy_id"): "nc_leave_policy.leave_policy_id",
        ("nc_leave_request", "leave_type_id"): "nc_leave_type.leave_type_id",
        ("nc_leave_request", "assigned_approver_user_id"): "nc_user.user_id",
        ("nc_leave_request", "submitted_by_user_id"): "nc_user.user_id",
        ("nc_leave_request", "hr_exception_by"): "nc_user.user_id",
        ("nc_leave_request_day", "leave_request_code"): "nc_leave_request.leave_request_code",
        ("nc_leave_request_day", "job_code"): "nc_employee_details.job_code",
        ("nc_leave_allocation", "leave_request_day_id"): "nc_leave_request_day.leave_request_day_id",
        ("nc_leave_allocation", "leave_balance_bucket_id"): "nc_leave_balance_bucket.leave_balance_bucket_id",
        ("nc_leave_request_action", "leave_request_code"): "nc_leave_request.leave_request_code",
        ("nc_leave_request_action", "actor_user_id"): "nc_user.user_id",
        ("nc_leave_cancellation", "leave_request_code"): "nc_leave_request.leave_request_code",
        ("nc_leave_cancellation", "requested_by_user_id"): "nc_user.user_id",
        ("nc_leave_cancellation_day", "leave_cancellation_id"): "nc_leave_cancellation.leave_cancellation_id",
        ("nc_leave_cancellation_day", "leave_request_day_id"): "nc_leave_request_day.leave_request_day_id",
        ("nc_leave_transaction", "job_code"): "nc_employee_details.job_code",
        ("nc_leave_transaction", "leave_type_id"): "nc_leave_type.leave_type_id",
        ("nc_leave_transaction", "leave_balance_bucket_id"): "nc_leave_balance_bucket.leave_balance_bucket_id",
        ("nc_leave_transaction", "leave_allocation_id"): "nc_leave_allocation.leave_allocation_id",
        ("nc_leave_transaction", "leave_request_action_id"): "nc_leave_request_action.leave_request_action_id",
        ("nc_leave_transaction", "leave_request_code"): "nc_leave_request.leave_request_code",
        ("nc_leave_transaction", "leave_request_day_id"): "nc_leave_request_day.leave_request_day_id",
        ("nc_leave_transaction", "leave_cancellation_id"): "nc_leave_cancellation.leave_cancellation_id",
        ("nc_leave_transaction", "leave_cancellation_day_id"): "nc_leave_cancellation_day.leave_cancellation_day_id",
        ("nc_leave_transaction", "reverses_transaction_id"): "nc_leave_transaction.leave_transaction_id",
        ("nc_leave_transaction", "actor_user_id"): "nc_user.user_id",
        ("nc_leave_outbox", "job_code"): "nc_employee_details.job_code",
        ("nc_leave_outbox", "leave_request_code"): "nc_leave_request.leave_request_code",
        ("nc_leave_outbox", "leave_cancellation_id"): "nc_leave_cancellation.leave_cancellation_id",
        ("nc_notification", "outbox_id"): "nc_leave_outbox.outbox_id",
        ("nc_notification", "recipient_user_id"): "nc_user.user_id",
        ("nc_notification", "leave_request_code"): "nc_leave_request.leave_request_code",
        ("nc_notification", "leave_cancellation_id"): "nc_leave_cancellation.leave_cancellation_id",
    }
    declared = {
        (table_name, column.name): foreign_key
        for table_name in LEAVE_TABLES
        for column in _table(table_name).columns
        for foreign_key in column.foreign_keys
    }
    assert set(declared) == set(expected)
    for key, target in expected.items():
        foreign_key = declared[key]
        assert foreign_key.target_fullname == target
        assert foreign_key.ondelete == "NO ACTION"


def test_named_uniqueness_and_partial_indexes():
    assert _table("nc_leave_policy").c.version_number.unique or any(
        constraint.name == "uq_nc_leave_policy_version"
        for constraint in _table("nc_leave_policy").constraints
    )
    current = _index("nc_leave_policy", "uq_nc_leave_policy_one_current")
    assert current.unique is True
    assert _where_sql(current) == "effective_to IS NULL"

    holiday = _index("nc_company_holiday", "uq_nc_company_holiday_current_date")
    assert holiday.unique is True
    assert _where_sql(holiday) == "is_current"

    accrual = _index("nc_leave_balance_bucket", "uq_nc_leave_bucket_accrual_period")
    assert accrual.unique is True
    assert _where_sql(accrual) == "accrual_period IS NOT NULL"
    fifo = _index("nc_leave_balance_bucket", "ix_nc_leave_bucket_fifo")
    assert [column.name for column in fifo.columns] == [
        "job_code",
        "type_code",
        "leave_year",
        "credit_date",
        "leave_balance_bucket_id",
    ]

    active = _index("nc_leave_request_day", "uq_nc_leave_request_day_active_session")
    assert active.unique is True
    assert _where_sql(active) == "blocks_calendar = true"
    for name in (
        "uq_nc_leave_type_policy_code",
        "uq_nc_leave_balance_owner_year",
        "uq_nc_leave_bucket_idempotency",
        "uq_nc_leave_allocation_cycle",
        "uq_nc_leave_request_day_session",
        "uq_nc_leave_cancellation_day_once",
        "uq_nc_leave_transaction_idempotency",
        "uq_nc_leave_outbox_idempotency",
        "uq_nc_notification_outbox_recipient",
    ):
        table_name = next(
            candidate
            for candidate in LEAVE_TABLES
            if any(constraint.name == name for constraint in _table(candidate).constraints)
        )
        assert table_name


def test_check_constraints_cover_the_approved_predicates():
    policy = _check_sql("nc_leave_policy")
    assert "effective_to IS NULL OR effective_to >= effective_from" in policy
    assert "retroactive_window_days >= 0" in policy
    type_sql = _check_sql("nc_leave_type")
    assert "is_paid = true" in type_sql
    assert "allow_carry_forward = false AND carry_forward_cap IS NULL" in type_sql
    bucket = _check_sql("nc_leave_balance_bucket")
    assert "make_date(leave_year, 1, 1)" in bucket
    assert "original_quantity > 0" in bucket
    balance = _check_sql("nc_leave_balance")
    assert "credited_quantity >= reserved_quantity + used_quantity" in balance
    request = _check_sql("nc_leave_request")
    assert "EXTRACT(YEAR FROM start_date) = leave_year" in request
    assert "reservation_cycle = 1" in request
    assert "(total_quantity * 2) = trunc(total_quantity * 2)" in request
    assert "reservation_cycle = 1" in _check_sql("nc_leave_allocation")
    assert "quantity = 0.5000" in _check_sql("nc_leave_request_day")
    action_actor = next(
        constraint
        for constraint in _table("nc_leave_request_action").constraints
        if getattr(constraint, "name", None) == "ck_nc_leave_request_action_actor"
    )
    assert str(action_actor.sqltext) == "actor_kind IN ('employee', 'manager', 'hr')"
    assert "actor_kind IN ('employee', 'manager', 'hr')" in _check_sql("nc_leave_cancellation")
    transaction = _check_sql("nc_leave_transaction")
    assert "actor_kind = 'system' AND actor_user_id IS NULL" in transaction
    assert "credited_delta <> 0" in transaction
    assert "hr_adjustment" in transaction
    holiday = _check_sql("nc_company_holiday")
    assert "supersedes_holiday_id IS NULL AND correction_reason IS NULL" in holiday
    outbox = _check_sql("nc_leave_outbox")
    assert "email_status IS NULL OR email_status IN" in outbox
    # 20261207_31 added the 'payslip' module for payslip-available notifications.
    assert "module IN ('lms', 'payroll', 'employee_details', 'payslip')" in _check_sql(
        "nc_notification"
    )


def test_available_quantity_is_a_stored_generated_column():
    balance = _table("nc_leave_balance").c.available_quantity
    bucket = _table("nc_leave_balance_bucket").c.available_quantity
    assert balance.computed.persisted is True
    assert bucket.computed.persisted is True
    assert "credited_quantity - reserved_quantity" in str(balance.computed.sqltext)
    assert "original_quantity - reserved_quantity" in str(bucket.computed.sqltext)
    balance_ddl = str(CreateTable(_table("nc_leave_balance")).compile(dialect=DIALECT))
    bucket_ddl = str(CreateTable(_table("nc_leave_balance_bucket")).compile(dialect=DIALECT))
    assert "GENERATED ALWAYS AS" in balance_ddl
    assert "STORED" in balance_ddl
    assert "GENERATED ALWAYS AS" in bucket_ddl


def test_partial_indexes_compile_with_their_predicates():
    current = str(
        CreateIndex(_index("nc_leave_policy", "uq_nc_leave_policy_one_current")).compile(
            dialect=DIALECT
        )
    )
    assert "UNIQUE" in current
    assert "WHERE effective_to IS NULL" in current
    active = str(
        CreateIndex(
            _index("nc_leave_request_day", "uq_nc_leave_request_day_active_session")
        ).compile(dialect=DIALECT)
    )
    assert "WHERE blocks_calendar = true" in active


def test_relationships_are_paired_and_user_has_no_leave_collection():
    pairs = (
        (nc_leave_policy, "leave_types", nc_leave_type, "policy"),
        (nc_leave_balance, "buckets", nc_leave_balance_bucket, "balance"),
        (nc_leave_balance_bucket, "source_bucket", nc_leave_balance_bucket, "carried_buckets"),
        (nc_leave_request, "days", nc_leave_request_day, "request"),
        (nc_leave_request, "actions", nc_leave_request_action, "request"),
        (nc_leave_request, "cancellations", nc_leave_cancellation, "request"),
        (nc_leave_request_day, "allocations", nc_leave_allocation, "request_day"),
        (nc_leave_request_day, "cancellation_day", nc_leave_cancellation_day, "request_day"),
        (nc_leave_cancellation, "days", nc_leave_cancellation_day, "cancellation"),
        (nc_leave_balance_bucket, "allocations", nc_leave_allocation, "bucket"),
        (nc_leave_balance_bucket, "transactions", nc_leave_transaction, "bucket"),
        (nc_leave_allocation, "transactions", nc_leave_transaction, "allocation"),
        (nc_leave_outbox, "notifications", nc_notification, "outbox"),
        (nc_company_holiday, "supersedes", nc_company_holiday, "replacements"),
        (nc_leave_transaction, "reverses_transaction", nc_leave_transaction, "reversing_transactions"),
    )
    for left, left_name, right, right_name in pairs:
        assert getattr(left, left_name).property.back_populates == right_name
        assert getattr(right, right_name).property.back_populates == left_name
    assert nc_leave_request_day.cancellation_day.property.uselist is False
    assert "leave_types" not in nc_user.__mapper__.relationships
    assert "buckets" not in nc_EmployeeDetails.__mapper__.relationships
    configure_mappers()


def test_string_codes_are_not_postgresql_enums():
    for table_name, column_name, length in (
        ("nc_leave_type", "type_code", 10),
        ("nc_leave_request", "status", 20),
        ("nc_leave_request_day", "session", 20),
        ("nc_leave_transaction", "entry_type", 40),
        ("nc_leave_outbox", "event_type", 50),
    ):
        column = _table(table_name).c[column_name]
        assert isinstance(column.type, String)
        assert column.type.length == length
        assert not column.type.__class__.__name__.endswith("Enum")


def test_employee_employment_columns_are_mapped():
    table = _table("nc_employee_details")
    manager = table.c.reporting_manager_user_id
    joining = table.c.date_of_joining
    last_working = table.c.last_working_date
    assert manager.nullable is True
    assert manager.unique is not True
    assert isinstance(joining.type, Date)
    assert joining.nullable is True
    assert isinstance(last_working.type, Date)
    assert last_working.nullable is True
    foreign_key = next(iter(manager.foreign_keys))
    assert foreign_key.column.table.name == "nc_user"
    assert foreign_key.column.name == "user_id"
    assert foreign_key.ondelete == "NO ACTION"
    checks = {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert "ck_nc_employee_details_employment_dates" in checks
    indexes = {index.name: index for index in table.indexes}
    manager_index = indexes["ix_nc_employee_details_reporting_manager_user_id"]
    assert [column.name for column in manager_index.columns] == [
        "reporting_manager_user_id"
    ]
    assert manager_index.unique is False


def test_alembic_environment_registers_leave_models_through_models_leaves():
    source = (ROOT / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "import models.leaves" in source
    assert "models.leave_policy" not in source
    assert "models.leave_balance" not in source
    assert 'attributes.get("connection")' in source
    before_online, online = source.split("def run_migrations_online", 1)
    assert "from database import engine" not in before_online
    assert "with engine.begin() as connection:" in online
    assert "with engine.connect()" not in online


def test_leave_api_registers_the_new_leave_models():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import main\n"
                "import sys\n"
                "from database import Base\n"
                "from models.leave_balance import nc_leave_balance\n"
                "from models.leave_request import nc_leave_request\n"
                "from sqlalchemy.orm import configure_mappers\n"
                "configure_mappers()\n"
                "assert Base.metadata.tables['nc_leave_balance'] is nc_leave_balance.__table__\n"
                "assert Base.metadata.tables['nc_leave_request'] is nc_leave_request.__table__\n"
                "assert 'leave_balance_code' not in nc_leave_balance.__table__.c\n"
                "assert 'approvedBy' not in nc_leave_request.__table__.c\n"
                "assert 'models.leaves' not in sys.modules\n"
                "paths = {getattr(route, 'path', '') for route in main.app.routes}\n"
                "assert '/api/1.0/leaves/balances' in paths\n"
                "assert '/api/1.0/createLeaves' not in paths\n"
            ),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_leave_registration_module_uses_the_new_tables():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import models.leaves\n"
                "import models.leave_balance\n"
                "from database import Base\n"
                "from models.leave_balance import nc_leave_balance\n"
                "from models.leave_request import nc_leave_request\n"
                "registered = {\n"
                "    'nc_leave_policy', 'nc_leave_type', 'nc_company_holiday',\n"
                "    'nc_leave_balance', 'nc_leave_balance_bucket', 'nc_leave_request',\n"
                "    'nc_leave_request_day', 'nc_leave_allocation', 'nc_leave_request_action',\n"
                "    'nc_leave_cancellation', 'nc_leave_cancellation_day',\n"
                "    'nc_leave_transaction', 'nc_leave_outbox', 'nc_notification',\n"
                "}\n"
                "assert registered <= set(Base.metadata.tables)\n"
                "assert Base.metadata.tables['nc_leave_balance'] is nc_leave_balance.__table__\n"
                "assert Base.metadata.tables['nc_leave_request'] is nc_leave_request.__table__\n"
                "assert 'leave_balance_code' not in nc_leave_balance.__table__.c\n"
                "assert 'approvedBy' not in nc_leave_request.__table__.c\n"
                "assert not hasattr(models.leaves, '__tablename__')\n"
            ),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr




def test_leave_revision_matches_the_registered_models():
    versions = ROOT / "alembic" / "versions"
    initial = (versions / "6653aefa3eac_initial_schema.py").read_text(encoding="utf-8")

    assert "revision: str = '6653aefa3eac'" in initial
    assert "nc_leave_policy" not in initial

    matches = sorted(versions.glob("*_leave_management.py"))
    assert [path.name for path in matches] == ["e7a1c4b89f20_leave_management.py"]

    source = re.sub(r'"\s*"', "", matches[0].read_text(encoding="utf-8"))
    assert 'revision: str = "e7a1c4b89f20"' in source
    assert 'down_revision: Union[str, Sequence[str], None] = "b7e3c1a09f21"' in source

    upgrade, downgrade = source.split("def downgrade", 1)

    created = re.findall(r'op\.create_table\(\s*"([^"]+)"', upgrade)
    assert created == [*LEAVE_TABLES, "nc_leave_hr_reviewer"]

    removal = (versions / "b7e2c91a4d08_remove_leave_hr_reviewer.py").read_text(encoding="utf-8")
    assert 'revision: str = "b7e2c91a4d08"' in removal
    assert 'down_revision: Union[str, Sequence[str], None] = "e7a1c4b89f20"' in removal

    removal_upgrade, removal_downgrade = removal.split("def downgrade", 1)
    assert 'op.drop_table("nc_leave_hr_reviewer")' in removal_upgrade
    assert 'op.create_table(\n        "nc_leave_hr_reviewer"' in removal_downgrade

    policy = (versions / "c3a91e7b4d20_el_only_leave_policy.py").read_text(encoding="utf-8")
    assert 'revision: str = "c3a91e7b4d20"' in policy
    assert 'down_revision: Union[str, Sequence[str], None] = "b7e2c91a4d08"' in policy
    assert "DELETE FROM nc_leave_type WHERE type_code IN ('CL', 'SL')" in policy
    assert "annual_entitlement = 24.0000" in policy
    assert "does not delete" in policy

    assert re.findall(r'op\.drop_table\("([^"]+)"', upgrade) == [
        "nc_leave_request",
        "nc_leave_balance",
    ]

    assert re.findall(r'op\.drop_table\("([^"]+)"', downgrade) == [
        "nc_notification",
        "nc_leave_outbox",
        "nc_leave_hr_reviewer",
        "nc_leave_transaction",
        "nc_leave_cancellation_day",
        "nc_leave_cancellation",
        "nc_leave_request_action",
        "nc_leave_allocation",
        "nc_leave_request_day",
        "nc_leave_request",
        "nc_leave_balance_bucket",
        "nc_leave_balance",
        "nc_company_holiday",
        "nc_leave_type",
        "nc_leave_policy",
    ]

    assert re.findall(r'op\.create_table\(\s*"([^"]+)"', downgrade) == [
        "nc_leave_balance",
        "nc_leave_request",
    ]

    assert "leave_balance_code" in downgrade
    assert "approvedBy" in downgrade
    assert '"f1"' in downgrade
    assert '"f2"' in downgrade
    assert "ondelete" not in downgrade

    assert "DATE '2026-01-01'" in upgrade
    assert "'Casual Leave'" in upgrade
    assert "'Sick Leave'" in upgrade
    assert "'Earned Leave'" in upgrade
    assert "7.0000" in upgrade
    assert "16.0000" in upgrade
    assert "30.0000" in upgrade

    assert upgrade.index("reporting_manager_user_id") < upgrade.index(
        'op.drop_table("nc_leave_request")'
    )

    required = {
        "ck_nc_employee_details_employment_dates",
        "ix_nc_employee_details_reporting_manager_user_id",
        "nc_employee_details_reporting_manager_user_id_fkey",
    }

    for table_name in LEAVE_TABLES:
        table = _table(table_name)

        for constraint in table.constraints:
            if isinstance(constraint, (CheckConstraint, UniqueConstraint)) and constraint.name:
                if table_name == "nc_notification" and constraint.name in {
                    "ck_nc_notification_module",
                    "uq_nc_notification_type_resource",
                }:
                    continue

                if constraint.name == "ck_nc_leave_transaction_entry_type":
                    # Widened by 20261210_33 (encashment); checked against that revision.
                    later = (versions / "20261210_33_el_policy_encashment.py").read_text(encoding="utf-8")
                    assert '"ck_nc_leave_transaction_entry_type"' in later
                    assert '_NEW_TYPES = _OLD_TYPES + ("encashment",)' in later
                    continue

                if isinstance(constraint, CheckConstraint):
                    assert str(constraint.sqltext) in source

                required.add(constraint.name)

        for index in table.indexes:
            if (
                table_name == "nc_notification"
                and index.name == "uq_nc_notification_recipient_type_resource"
            ):
                continue

            required.add(index.name)

        for column in table.columns:
            for foreign_key in column.foreign_keys:
                assert foreign_key.ondelete == "NO ACTION"
                assert (
                    f"{foreign_key.column.table.name}.{foreign_key.column.name}"
                    in upgrade
                )

    employment_dates = next(
        constraint
        for constraint in _table("nc_employee_details").constraints
        if getattr(constraint, "name", None)
        == "ck_nc_employee_details_employment_dates"
    )
    assert str(employment_dates.sqltext) in source

    missing = sorted(name for name in required if name not in source)
    assert missing == []
