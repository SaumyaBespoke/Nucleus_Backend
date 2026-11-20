"""PostgreSQL checks for confirmed payroll publication.

The connection comes only from PAYROLL_VALIDATION_DATABASE_URL. These tests
refuse every other database name, including the application database.
"""

import hashlib
import os
import threading
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from services.ai.confirmation import ConfirmationInvalid, execute_confirmation
from services.ai.payroll.mutations import PUBLISH_PAYROLL_RUN
from services.payroll import pdf_storage
from tests.test_ai_confirmation_postgres import (
    _OwnedRows,
    _confirmation_state,
    _insert_confirmation,
)
from tests.test_ai_employee_mutation_postgres import _conversation, _spare_code


ALLOWED_DATABASE = "nucleus_payroll_validation"


def _database_name(url: str) -> str:
    return urlparse(url).path.lstrip("/").split("/")[0]


@pytest.fixture(scope="module")
def database():
    url = os.environ.get("PAYROLL_VALIDATION_DATABASE_URL", "").strip()
    if _database_name(url) != ALLOWED_DATABASE:
        pytest.fail(
            "PAYROLL_VALIDATION_DATABASE_URL must name nucleus_payroll_validation.",
            pytrace=False,
        )
    engine = create_engine(url, pool_size=5, max_overflow=0)
    with engine.connect() as connection:
        current = connection.execute(text("SELECT current_database()")).scalar_one()
    if current != ALLOWED_DATABASE:
        engine.dispose()
        pytest.fail(
            "PostgreSQL connection is not nucleus_payroll_validation.",
            pytrace=False,
        )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield engine, factory
    engine.dispose()


@pytest.fixture
def payslip_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(pdf_storage, "PAYSLIP_STORAGE_ROOT", tmp_path)
    return tmp_path


def _insert_user(session, owned, *, access_level, deleted=False, status=1):
    member_id = uuid.uuid4()
    session.execute(
        text(
            'INSERT INTO nc_user (user_id, user_code, "accessLevel", deleted, status) '
            "VALUES (:user_id, :user_code, :access_level, :deleted, :status)"
        ),
        {
            "user_id": member_id,
            "user_code": _spare_code(session, "nc_user", "user_code"),
            "access_level": access_level,
            "deleted": deleted,
            "status": status,
        },
    )
    owned.extra_members.append(member_id)
    return member_id


def _unused_period(session):
    taken = {
        row[0]
        for row in session.execute(text("SELECT pay_period FROM nc_payroll_run")).all()
    }
    for year in range(2090, 2200):
        for month in range(1, 13):
            period = f"{year:04d}-{month:02d}"
            if period not in taken:
                return period
    raise RuntimeError("could not choose an unused pay period")


def _insert_run(session, owner_id, *, lifecycle="preparing"):
    run_code = uuid.uuid4()
    session.execute(
        text(
            "INSERT INTO nc_payroll_run ("
            "payroll_run_code, pay_period, lifecycle_status, created_by"
            ") VALUES (:run_code, :pay_period, :lifecycle, :created_by)"
        ),
        {
            "run_code": run_code,
            "pay_period": _unused_period(session),
            "lifecycle": lifecycle,
            "created_by": owner_id,
        },
    )
    return run_code


def _insert_payslip(session, *, run_code, employee_id, lifecycle, file_path, created_by):
    payslip_code = uuid.uuid4()
    period = session.execute(
        text("SELECT pay_period FROM nc_payroll_run WHERE payroll_run_code = :run_code"),
        {"run_code": run_code},
    ).scalar_one()
    session.execute(
        text(
            "INSERT INTO nc_payslip ("
            "payslip_code, job_code, payroll_run_code, pay_period, lifecycle_status, "
            "version, payslip_file_path, created_by"
            ") VALUES ("
            ":payslip_code, :job_code, :run_code, :pay_period, :lifecycle, "
            "1, :file_path, :created_by)"
        ),
        {
            "payslip_code": payslip_code,
            "job_code": employee_id,
            "run_code": run_code,
            "pay_period": period,
            "lifecycle": lifecycle,
            "file_path": file_path,
            "created_by": created_by,
        },
    )
    return payslip_code


def _write_pdf(directory: Path) -> Path:
    path = directory / f"{uuid.uuid4().hex}.pdf"
    path.write_bytes(b"%PDF-1.4\n")
    return path


def _delete_runs(session, run_codes):
    for run_code in run_codes:
        session.execute(
            text(
                "DELETE FROM nc_payroll_notification AS notification "
                "USING nc_payslip AS payslip "
                "WHERE notification.resource_code = payslip.payslip_code "
                "AND payslip.payroll_run_code = :run_code"
            ),
            {"run_code": run_code},
        )
        session.execute(
            text(
                "DELETE FROM nc_payslip_line WHERE payslip_code IN ("
                "SELECT payslip_code FROM nc_payslip WHERE payroll_run_code = :run_code)"
            ),
            {"run_code": run_code},
        )
        session.execute(
            text("DELETE FROM nc_payroll_audit_event WHERE payroll_run_code = :run_code"),
            {"run_code": run_code},
        )
        session.execute(
            text("DELETE FROM nc_payslip WHERE payroll_run_code = :run_code"),
            {"run_code": run_code},
        )
        session.execute(
            text("DELETE FROM nc_payroll_run WHERE payroll_run_code = :run_code"),
            {"run_code": run_code},
        )


def _run_state(engine, run_code):
    with engine.connect() as connection:
        run = connection.execute(
            text(
                "SELECT lifecycle_status FROM nc_payroll_run "
                "WHERE payroll_run_code = :run_code"
            ),
            {"run_code": run_code},
        ).scalar_one()
        payslips = connection.execute(
            text(
                "SELECT lifecycle_status FROM nc_payslip "
                "WHERE payroll_run_code = :run_code ORDER BY lifecycle_status"
            ),
            {"run_code": run_code},
        ).scalars().all()
        notifications = connection.execute(
            text(
                "SELECT count(*) FROM nc_payroll_notification AS notification "
                "JOIN nc_payslip AS payslip ON payslip.payslip_code = notification.resource_code "
                "WHERE payslip.payroll_run_code = :run_code"
            ),
            {"run_code": run_code},
        ).scalar_one()
    return run, list(payslips), notifications


def _status(engine, token):
    token_hash = hashlib.sha256(token.encode("utf-8")).digest()
    with engine.connect() as connection:
        return _confirmation_state(connection, token_hash).status


def _actor(member_id, conversation_id):
    return type("Actor", (), {"member_id": member_id, "conversation_id": conversation_id})()


def _consume(factory, member_id, conversation_id, token):
    session = factory()
    try:
        session.execute(text("SET lock_timeout = '8s'"))
        return execute_confirmation(
            session,
            member_id=member_id,
            token=token,
            conversation_id=conversation_id,
        )
    finally:
        session.close()


def test_postgres_payroll_admin_can_publish_a_reviewed_run(
    database, monkeypatch, payslip_directory,
):
    engine, factory = database
    deliveries = []
    files = []

    def deliver(codes):
        with engine.connect() as connection:
            deliveries.append(connection.execute(
                text(
                    "SELECT lifecycle_status FROM nc_payroll_run "
                    "WHERE payroll_run_code = :run_code"
                ),
                {"run_code": run_code},
            ).scalar_one())
        deliveries.append(list(codes))

    def generated(*args, **kwargs):
        files.append("pdf")

    monkeypatch.setattr("services.payroll.notifications.deliver_notification_emails", deliver)
    monkeypatch.setattr("services.payroll.pdf_generation.generate_payslip_pdf", generated)
    monkeypatch.setattr("services.payroll.pdf_generation.delete_generated_payslip", generated)
    with _OwnedRows(factory) as owned:
        run_codes = []
        try:
            session = factory()
            try:
                session.execute(
                    text('UPDATE nc_user SET "accessLevel" = 4 WHERE user_id = :user_id'),
                    {"user_id": owned.member_id},
                )
                employee_id = _insert_user(session, owned, access_level=1)
                run_code = _insert_run(session, owned.member_id)
                run_codes.append(run_code)
                pdf = _write_pdf(payslip_directory)
                before = pdf.read_bytes()
                _insert_payslip(
                    session,
                    run_code=run_code,
                    employee_id=employee_id,
                    lifecycle="reviewed",
                    file_path=str(pdf),
                    created_by=owned.member_id,
                )
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

            _insert_confirmation(
                factory,
                owned,
                "postgres-publish",
                {"payroll_run_code": str(run_code)},
                tool_name=PUBLISH_PAYROLL_RUN,
            )
            published = _consume(
                factory, owned.member_id, owned.conversation_id, "postgres-publish",
            )
            state = _run_state(engine, run_code)
            assert published["lifecycle_status"] == "published"
            assert published["published_payslip_count"] == 1
            assert "payslip_file_path" not in published
            assert state == ("published", ["published"], 1)
            assert deliveries[0] == "published"
            assert len(deliveries[1]) == 1
            assert files == []
            assert pdf.read_bytes() == before
            with pytest.raises(ConfirmationInvalid):
                _consume(factory, owned.member_id, owned.conversation_id, "postgres-publish")
            assert _status(engine, "postgres-publish") == "consumed"
        finally:
            cleanup = factory()
            try:
                _delete_runs(cleanup, run_codes)
                cleanup.commit()
            finally:
                cleanup.close()


def test_postgres_publication_denials_leave_the_run_unchanged(
    database, monkeypatch, payslip_directory,
):
    engine, factory = database
    deliveries = []
    monkeypatch.setattr(
        "services.payroll.notifications.deliver_notification_emails",
        lambda codes: deliveries.append(codes),
    )
    with _OwnedRows(factory) as owned:
        run_codes = []
        try:
            session = factory()
            try:
                session.execute(
                    text('UPDATE nc_user SET "accessLevel" = 4 WHERE user_id = :user_id'),
                    {"user_id": owned.member_id},
                )
                employee_id = _insert_user(session, owned, access_level=1)
                run_code = _insert_run(session, owned.member_id)
                run_codes.append(run_code)
                pdf = _write_pdf(payslip_directory)
                _insert_payslip(
                    session,
                    run_code=run_code,
                    employee_id=employee_id,
                    lifecycle="reviewed",
                    file_path=str(pdf),
                    created_by=owned.member_id,
                )
                draft_run = _insert_run(session, owned.member_id)
                run_codes.append(draft_run)
                _insert_payslip(
                    session,
                    run_code=draft_run,
                    employee_id=employee_id,
                    lifecycle="draft",
                    file_path=str(pdf),
                    created_by=owned.member_id,
                )
                missing_run = _insert_run(session, owned.member_id)
                run_codes.append(missing_run)
                _insert_payslip(
                    session,
                    run_code=missing_run,
                    employee_id=employee_id,
                    lifecycle="reviewed",
                    file_path=str(payslip_directory / "missing.pdf"),
                    created_by=owned.member_id,
                )
                other_run = _insert_run(session, owned.member_id)
                run_codes.append(other_run)
                actors = {}
                for access_level in (1, 3, 5):
                    member_id = _insert_user(session, owned, access_level=access_level)
                    actors[access_level] = _actor(member_id, _conversation(session, member_id))
                inactive_id = _insert_user(session, owned, access_level=4, status=0)
                actors["inactive"] = _actor(inactive_id, _conversation(session, inactive_id))
                deleted_id = _insert_user(session, owned, access_level=4, deleted=True)
                actors["deleted"] = _actor(deleted_id, _conversation(session, deleted_id))
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

            document = {"payroll_run_code": str(run_code)}
            for access_level in (1, 3, 5):
                token = f"postgres-role-{access_level}"
                _insert_confirmation(
                    factory, actors[access_level], token, document, tool_name=PUBLISH_PAYROLL_RUN,
                )
                with pytest.raises(HTTPException) as denied:
                    _consume(
                        factory,
                        actors[access_level].member_id,
                        actors[access_level].conversation_id,
                        token,
                    )
                assert denied.value.status_code == 403
                assert denied.value.detail == "Access denied"
                assert _status(engine, token) == "pending"

            _insert_confirmation(
                factory, actors["inactive"], "postgres-inactive-payroll", document,
                tool_name=PUBLISH_PAYROLL_RUN,
            )
            with pytest.raises(HTTPException) as inactive:
                _consume(
                    factory,
                    actors["inactive"].member_id,
                    actors["inactive"].conversation_id,
                    "postgres-inactive-payroll",
                )
            assert inactive.value.status_code == 403
            assert inactive.value.detail == "Inactive Payroll Admin cannot access payroll"

            _insert_confirmation(
                factory, actors["deleted"], "postgres-deleted-payroll", document,
                tool_name=PUBLISH_PAYROLL_RUN,
            )
            with pytest.raises(HTTPException) as deleted:
                _consume(
                    factory,
                    actors["deleted"].member_id,
                    actors["deleted"].conversation_id,
                    "postgres-deleted-payroll",
                )
            assert deleted.value.status_code == 401

            _insert_confirmation(
                factory, owned, "postgres-revoked-payroll", document, tool_name=PUBLISH_PAYROLL_RUN,
            )
            revoked = factory()
            try:
                revoked.execute(
                    text('UPDATE nc_user SET "accessLevel" = 1 WHERE user_id = :user_id'),
                    {"user_id": owned.member_id},
                )
                revoked.commit()
            finally:
                revoked.close()
            with pytest.raises(HTTPException) as revoked_error:
                _consume(factory, owned.member_id, owned.conversation_id, "postgres-revoked-payroll")
            assert revoked_error.value.status_code == 403
            restored = factory()
            try:
                restored.execute(
                    text('UPDATE nc_user SET "accessLevel" = 4 WHERE user_id = :user_id'),
                    {"user_id": owned.member_id},
                )
                restored.commit()
            finally:
                restored.close()

            _insert_confirmation(
                factory, owned, "postgres-draft-payroll",
                {"payroll_run_code": str(draft_run)}, tool_name=PUBLISH_PAYROLL_RUN,
            )
            with pytest.raises(HTTPException) as draft:
                _consume(factory, owned.member_id, owned.conversation_id, "postgres-draft-payroll")
            assert draft.value.status_code == 409
            assert draft.value.detail == "No reviewed payslips are available for publication"

            _insert_confirmation(
                factory, owned, "postgres-missing-pdf",
                {"payroll_run_code": str(missing_run)}, tool_name=PUBLISH_PAYROLL_RUN,
            )
            with pytest.raises(HTTPException) as missing:
                _consume(factory, owned.member_id, owned.conversation_id, "postgres-missing-pdf")
            assert missing.value.status_code == 409
            assert missing.value.detail == "A payslip PDF is unavailable for batch publication"

            _insert_confirmation(
                factory, owned, "postgres-substitute-payroll", document, tool_name=PUBLISH_PAYROLL_RUN,
            )
            substituted = factory()
            try:
                substituted.execute(
                    text(
                        "UPDATE nc_ai_confirmation SET argument_document = jsonb_set("
                        "argument_document, '{payroll_run_code}', to_jsonb(CAST(:run_code AS text))"
                        ") WHERE token_hash = :token_hash"
                    ),
                    {
                        "run_code": str(other_run),
                        "token_hash": hashlib.sha256(b"postgres-substitute-payroll").digest(),
                    },
                )
                substituted.commit()
            finally:
                substituted.close()
            with pytest.raises(ConfirmationInvalid):
                _consume(
                    factory, owned.member_id, owned.conversation_id, "postgres-substitute-payroll",
                )

            assert _run_state(engine, run_code) == ("preparing", ["reviewed"], 0)
            assert _run_state(engine, draft_run)[0] == "preparing"
            assert _run_state(engine, missing_run) == ("preparing", ["reviewed"], 0)
            assert _run_state(engine, other_run) == ("preparing", [], 0)
            assert deliveries == []
            for token in (
                "postgres-inactive-payroll",
                "postgres-revoked-payroll",
                "postgres-draft-payroll",
                "postgres-missing-pdf",
                "postgres-substitute-payroll",
            ):
                assert _status(engine, token) == "pending"
        finally:
            cleanup = factory()
            try:
                _delete_runs(cleanup, run_codes)
                cleanup.commit()
            finally:
                cleanup.close()


def test_postgres_publication_failure_rolls_back_and_email_waits(
    database, monkeypatch, payslip_directory,
):
    engine, factory = database
    deliveries = []

    def deliver(codes):
        deliveries.append(codes)

    def boom(*args, **kwargs):
        raise SQLAlchemyError("forced payroll failure")

    monkeypatch.setattr("services.payroll.notifications.deliver_notification_emails", deliver)
    monkeypatch.setattr("services.payroll.workflow.record_payroll_event", boom)
    with _OwnedRows(factory) as owned:
        run_codes = []
        try:
            session = factory()
            try:
                session.execute(
                    text('UPDATE nc_user SET "accessLevel" = 4 WHERE user_id = :user_id'),
                    {"user_id": owned.member_id},
                )
                employee_id = _insert_user(session, owned, access_level=1)
                run_code = _insert_run(session, owned.member_id)
                run_codes.append(run_code)
                pdf = _write_pdf(payslip_directory)
                _insert_payslip(
                    session,
                    run_code=run_code,
                    employee_id=employee_id,
                    lifecycle="reviewed",
                    file_path=str(pdf),
                    created_by=owned.member_id,
                )
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()
            _insert_confirmation(
                factory, owned, "postgres-payroll-rollback",
                {"payroll_run_code": str(run_code)}, tool_name=PUBLISH_PAYROLL_RUN,
            )
            with pytest.raises(SQLAlchemyError):
                _consume(
                    factory, owned.member_id, owned.conversation_id, "postgres-payroll-rollback",
                )
            assert _run_state(engine, run_code) == ("preparing", ["reviewed"], 0)
            assert _status(engine, "postgres-payroll-rollback") == "pending"
            assert deliveries == []
            assert pdf.read_bytes() == b"%PDF-1.4\n"
        finally:
            cleanup = factory()
            try:
                _delete_runs(cleanup, run_codes)
                cleanup.commit()
            finally:
                cleanup.close()


def test_postgres_concurrent_publication_executes_once(
    database, monkeypatch, payslip_directory,
):
    engine, factory = database
    seen = []

    def deliver(codes):
        with engine.connect() as connection:
            seen.append(connection.execute(
                text(
                    "SELECT lifecycle_status FROM nc_payroll_run "
                    "WHERE payroll_run_code = :run_code"
                ),
                {"run_code": run_code},
            ).scalar_one())

    monkeypatch.setattr("services.payroll.notifications.deliver_notification_emails", deliver)
    with _OwnedRows(factory) as owned:
        run_codes = []
        try:
            session = factory()
            try:
                session.execute(
                    text('UPDATE nc_user SET "accessLevel" = 4 WHERE user_id = :user_id'),
                    {"user_id": owned.member_id},
                )
                employee_id = _insert_user(session, owned, access_level=1)
                run_code = _insert_run(session, owned.member_id)
                run_codes.append(run_code)
                _insert_payslip(
                    session,
                    run_code=run_code,
                    employee_id=employee_id,
                    lifecycle="reviewed",
                    file_path=str(_write_pdf(payslip_directory)),
                    created_by=owned.member_id,
                )
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()
            _insert_confirmation(
                factory, owned, "postgres-publish-race",
                {"payroll_run_code": str(run_code)}, tool_name=PUBLISH_PAYROLL_RUN,
            )
            barrier = threading.Barrier(2)
            outcomes = []

            def worker():
                barrier.wait()
                try:
                    _consume(
                        factory, owned.member_id, owned.conversation_id, "postgres-publish-race",
                    )
                    outcomes.append("ok")
                except ConfirmationInvalid:
                    outcomes.append("invalid")

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            assert sorted(outcomes) == ["invalid", "ok"]
            assert seen == ["published"]
            assert _run_state(engine, run_code) == ("published", ["published"], 1)
            with pytest.raises(ConfirmationInvalid):
                _consume(
                    factory, owned.member_id, owned.conversation_id, "postgres-publish-race",
                )
        finally:
            cleanup = factory()
            try:
                _delete_runs(cleanup, run_codes)
                cleanup.commit()
            finally:
                cleanup.close()
