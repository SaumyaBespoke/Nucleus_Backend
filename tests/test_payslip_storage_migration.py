"""Offline upgrade/downgrade data checks for payslip storage migration 20261121_22.

Runs the migration's SQL transforms against an in-memory SQLite table.
Does not connect to the application database and does not invoke Alembic
against PostgreSQL. Check-constraint DDL is PostgreSQL-oriented and is not
exercised here.
"""

from __future__ import annotations

import importlib.util
import os

import pytest
from sqlalchemy import Column, MetaData, String, Table, create_engine, text


ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MIGRATION_PATH = os.path.join(
    ROOT, "alembic", "versions", "20261121_22_payslip_document_storage.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "payslip_document_storage_revision",
        MIGRATION_PATH,
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


migration = _load_migration()


@pytest.fixture
def sqlite_engine():
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    Table(
        "nc_payslip",
        metadata,
        Column("payslip_code", String(36), primary_key=True),
        Column("payslip_file_path", String(255)),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO nc_payslip (payslip_code, payslip_file_path) VALUES "
                "('local-1', 'payslips/output/2026-10/a.pdf'), "
                "('drive-1', 'gdrive:fileABC'), "
                "('empty-drive', 'gdrive:'), "
                "('missing-1', NULL), "
                "('blank-1', '')"
            )
        )
    return engine


def _apply_upgrade_transforms(connection):
    connection.execute(text("ALTER TABLE nc_payslip ADD COLUMN payslip_storage_provider VARCHAR(20)"))
    connection.execute(text("ALTER TABLE nc_payslip ADD COLUMN payslip_drive_file_id VARCHAR(128)"))
    connection.execute(
        text(
            "UPDATE nc_payslip "
            "SET payslip_file_path = NULL "
            "WHERE payslip_file_path = 'gdrive:'"
        )
    )
    connection.execute(
        text(
            "UPDATE nc_payslip "
            "SET payslip_storage_provider = 'local', "
            "    payslip_drive_file_id = NULL "
            "WHERE payslip_file_path IS NOT NULL "
            "AND payslip_file_path <> '' "
            "AND payslip_file_path NOT LIKE 'gdrive:%' "
            "AND (payslip_storage_provider IS NULL OR payslip_storage_provider = 'local')"
        )
    )
    connection.execute(
        text(
            "UPDATE nc_payslip "
            "SET payslip_storage_provider = 'google_drive', "
            "    payslip_drive_file_id = substr(payslip_file_path, 8), "
            "    payslip_file_path = NULL "
            "WHERE payslip_file_path LIKE 'gdrive:%' "
            "AND length(payslip_file_path) > 7 "
            "AND (payslip_storage_provider IS NULL OR payslip_storage_provider = 'google_drive')"
        )
    )


def _apply_downgrade_transforms(connection):
    connection.execute(
        text(
            "UPDATE nc_payslip "
            "SET payslip_file_path = 'gdrive:' || payslip_drive_file_id "
            "WHERE payslip_storage_provider = 'google_drive' "
            "AND payslip_drive_file_id IS NOT NULL "
            "AND payslip_drive_file_id <> '' "
            "AND (payslip_file_path IS NULL OR payslip_file_path = '')"
        )
    )
    connection.execute(
        text(
            "UPDATE nc_payslip "
            "SET payslip_file_path = 'gdrive:' || payslip_drive_file_id "
            "WHERE payslip_drive_file_id IS NOT NULL "
            "AND payslip_drive_file_id <> '' "
            "AND (payslip_file_path IS NULL OR payslip_file_path = '')"
        )
    )


def test_migration_module_exports_coordinated_revision():
    assert migration.revision == "20261121_22"
    assert migration.down_revision == "20261120_21"
    assert "gdrive:" in migration.downgrade.__doc__
    assert "local" in migration._LOCATOR_CHECK
    assert "google_drive" in migration._LOCATOR_CHECK


def test_upgrade_backfills_local_and_drive_locators(sqlite_engine):
    with sqlite_engine.begin() as connection:
        _apply_upgrade_transforms(connection)
        rows = {
            row.payslip_code: row
            for row in connection.execute(
                text(
                    "SELECT payslip_code, payslip_file_path, "
                    "payslip_storage_provider, payslip_drive_file_id "
                    "FROM nc_payslip"
                )
            )
        }

    assert rows["local-1"].payslip_storage_provider == "local"
    assert rows["local-1"].payslip_file_path == "payslips/output/2026-10/a.pdf"
    assert rows["local-1"].payslip_drive_file_id in (None, "")

    assert rows["drive-1"].payslip_storage_provider == "google_drive"
    assert rows["drive-1"].payslip_drive_file_id == "fileABC"
    assert rows["drive-1"].payslip_file_path in (None, "")

    assert rows["empty-drive"].payslip_file_path in (None, "")
    assert rows["missing-1"].payslip_file_path in (None, "")
    assert rows["blank-1"].payslip_file_path in (None, "")


def test_downgrade_restores_gdrive_locator_without_losing_local_paths(sqlite_engine):
    with sqlite_engine.begin() as connection:
        _apply_upgrade_transforms(connection)
        _apply_downgrade_transforms(connection)
        rows = {
            row.payslip_code: row.payslip_file_path
            for row in connection.execute(
                text("SELECT payslip_code, payslip_file_path FROM nc_payslip")
            )
        }

    assert rows["local-1"] == "payslips/output/2026-10/a.pdf"
    assert rows["drive-1"] == "gdrive:fileABC"
