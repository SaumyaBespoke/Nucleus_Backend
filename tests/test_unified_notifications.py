"""Unit tests for centralized in-app notifications (no live DB required)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError

from services.notifications.inbox import (
    MODULE_EMPLOYEE_DETAILS,
    MODULE_PAYROLL,
    create_in_app_notification,
)
from services.notifications.employee_events import (
    MEANINGFUL_PROFILE_FIELDS,
    notify_profile_updated,
)
from services.notifications import NotificationRecord


class _FakeSession:
    def __init__(self, *, fail_with: Exception | None = None):
        self.added = []
        self.fail_with = fail_with
        self._failed = False

    def begin_nested(self):
        session = self

        class _Nested:
            def __enter__(self_inner):
                return session

            def __exit__(self_inner, exc_type, exc, tb):
                return False

        return _Nested()

    def add(self, row):
        if self.fail_with is not None and not self._failed:
            self._failed = True
            raise self.fail_with
        self.added.append(row)

    def flush(self):
        return None


def _dedupe_integrity_error() -> IntegrityError:
    return IntegrityError(
        "duplicate key value violates unique constraint "
        '"uq_nc_notification_recipient_type_resource"',
        params=None,
        orig=Exception(
            'duplicate key value violates unique constraint '
            '"uq_nc_notification_recipient_type_resource"'
        ),
    )


def _fk_integrity_error() -> IntegrityError:
    class _Orig(Exception):
        def __init__(self):
            super().__init__(
                'insert or update on table "nc_notification" violates foreign key '
                'constraint "nc_notification_recipient_user_id_fkey"'
            )
            self.diag = SimpleNamespace(
                constraint_name="nc_notification_recipient_user_id_fkey"
            )

    return IntegrityError("fk", params=None, orig=_Orig())


def _check_integrity_error() -> IntegrityError:
    class _Orig(Exception):
        def __init__(self):
            super().__init__(
                'new row for relation "nc_notification" violates check constraint '
                '"ck_nc_notification_module"'
            )
            self.diag = SimpleNamespace(constraint_name="ck_nc_notification_module")

    return IntegrityError("check", params=None, orig=_Orig())


def test_create_in_app_notification_inserts_row():
    session = _FakeSession()
    recipient = uuid.uuid4()
    row = create_in_app_notification(
        session,
        recipient_user_id=recipient,
        module=MODULE_PAYROLL,
        notification_type="payslip_published",
        title="New payslip available",
        body="Your payslip for 2026-10 is now available.",
        resource_key=f"payslip_published:{uuid.uuid4()}",
        destination="/dashboard?open=time-payroll&view=payslips",
    )
    assert row is not None
    assert len(session.added) == 1
    assert session.added[0].module == MODULE_PAYROLL
    assert "140000" not in session.added[0].body


def test_create_in_app_notification_dedupes_on_resource_key_unique():
    session = _FakeSession(fail_with=_dedupe_integrity_error())
    result = create_in_app_notification(
        session,
        recipient_user_id=uuid.uuid4(),
        module=MODULE_PAYROLL,
        notification_type="payslip_published",
        title="New payslip available",
        body="Your payslip for 2026-10 is now available.",
        resource_key="payslip_published:same",
    )
    assert result is None


def test_create_in_app_notification_propagates_foreign_key_failure():
    session = _FakeSession(fail_with=_fk_integrity_error())
    with pytest.raises(IntegrityError) as caught:
        create_in_app_notification(
            session,
            recipient_user_id=uuid.uuid4(),
            module=MODULE_PAYROLL,
            notification_type="payslip_published",
            title="New payslip available",
            body="Your payslip for 2026-10 is now available.",
            resource_key="payslip_published:fk",
        )
    assert "recipient_user_id_fkey" in str(caught.value.orig)


def test_create_in_app_notification_propagates_check_constraint_failure():
    session = _FakeSession(fail_with=_check_integrity_error())
    with pytest.raises(IntegrityError) as caught:
        create_in_app_notification(
            session,
            recipient_user_id=uuid.uuid4(),
            module=MODULE_PAYROLL,
            notification_type="payslip_published",
            title="New payslip available",
            body="Your payslip for 2026-10 is now available.",
            resource_key="payslip_published:check",
        )
    assert "ck_nc_notification_module" in str(caught.value.orig)


def test_profile_notify_skips_non_meaningful_and_self_fields():
    session = _FakeSession()
    employee = SimpleNamespace(user_id=uuid.uuid4(), job_code=uuid.uuid4())
    notify_profile_updated(session, employee=employee, changed_fields=["consent_given", "consent_at"])
    assert session.added == []
    notify_profile_updated(session, employee=employee, changed_fields=["first_name", "dob"])
    assert len(session.added) == 1
    assert session.added[0].module == MODULE_EMPLOYEE_DETAILS
    assert "first_name" not in session.added[0].body.lower()


def test_meaningful_profile_fields_exclude_consent():
    assert "consent_given" not in MEANINGFUL_PROFILE_FIELDS
    assert "first_name" in MEANINGFUL_PROFILE_FIELDS


def test_notification_record_supports_optional_outbox():
    record = NotificationRecord(
        notification_id=uuid.uuid4(),
        outbox_id=None,
        recipient_user_id=uuid.uuid4(),
        module="payroll",
        notification_type="payslip_published",
        title="New payslip available",
        body="Your payslip for 2026-10 is now available.",
        destination="/dashboard?open=time-payroll&view=payslips",
        resource_key="payslip_published:x",
        leave_request_code=None,
        leave_cancellation_id=None,
        read_at=None,
        created_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )
    assert record.module == "payroll"
    assert record.outbox_id is None


def test_create_rejects_unsupported_module():
    session = _FakeSession()
    with pytest.raises(ValueError, match="unsupported notification module"):
        create_in_app_notification(
            session,
            recipient_user_id=uuid.uuid4(),
            module="finance",
            notification_type="x",
            title="t",
            body="b",
            resource_key="k",
        )


def test_employment_manager_notify_is_generic():
    from services.notifications.employee_events import notify_employment_fields_updated

    session = _FakeSession()
    employee = SimpleNamespace(user_id=uuid.uuid4(), job_code=uuid.uuid4())
    notify_employment_fields_updated(
        session,
        employee=employee,
        last_working_changed=False,
        manager_changed=True,
    )
    assert len(session.added) == 1
    assert session.added[0].notification_type == "employee_reporting_manager_updated"
    assert "manager" in session.added[0].body.lower()
    # No concrete manager identity in the message.
    assert "@" not in session.added[0].body


def test_list_notifications_module_filter_is_passed_to_query(monkeypatch):
    """Shared list path must filter by module in SQL, not only in callers."""
    from services.notifications import service as notification_service

    captured = {}

    class _Scalars:
        def all(self):
            return []

    class _Session:
        def scalar(self, statement):
            return 0

        def scalars(self, statement):
            captured["statement"] = statement
            return _Scalars()

    page = notification_service.list_notifications(
        _Session(),
        user_id=uuid.uuid4(),
        module="lms",
        limit=10,
    )
    assert page.total == 0
    assert page.notifications == ()
    # Compiled WHERE must include the module equality (service-level filter).
    compiled = str(captured["statement"])
    assert "module" in compiled.lower()

    # General inbox (module=None) must not force a module predicate.
    captured.clear()
    notification_service.list_notifications(
        _Session(),
        user_id=uuid.uuid4(),
        module=None,
        limit=10,
    )
    general = str(captured["statement"]).lower()
    assert "module" not in general or "module =" not in general.replace(" ", "")


def test_leave_notification_tool_requests_lms_module_only(monkeypatch):
    import json
    from types import SimpleNamespace as NS

    import security
    from services.ai.leave.tools import leave_tools

    member_id = uuid.uuid4()
    seen = {}

    def listed(session, *, user_id, module=None, limit=20, **kwargs):
        seen["user_id"] = user_id
        seen["module"] = module
        seen["limit"] = limit
        return NS(
            total=1,
            unread_count=1,
            offset=0,
            limit=limit,
            notifications=(
                NS(
                    recipient_user_id=user_id,
                    title="Leave approved",
                    body="Your leave was approved",
                    created_at="2026-04-01T00:00:00",
                    read_at=None,
                ),
            ),
        )

    class _User:
        accessLevel = security.EMPLOYEE
        deleted = False
        user_id = member_id
        status = True

    class _Db:
        user = _User()

        def rollback(self):
            return None

        def query(self, *args, **kwargs):
            class _Q:
                def filter(self, *a, **k):
                    return self

                def first(self):
                    return _User()

            return _Q()

    monkeypatch.setattr("services.ai.leave.tools.list_notifications", listed)
    tools = {item.name: item for item in leave_tools({"member_id": str(member_id)}, _Db())}
    body = json.loads(tools["list_leave_notifications"].invoke({}))
    assert seen["module"] == "lms"
    assert seen["user_id"] == member_id
    assert body[0]["title"] == "Leave approved"


def test_annual_tax_destination_matches_frontend_deep_link():
    from services.notifications.inbox import ANNUAL_TAX_DESTINATION

    assert ANNUAL_TAX_DESTINATION == (
        "/dashboard?open=time-payroll&view=annual-tax-statements"
    )


def test_annual_tax_publish_queues_unified_inbox_and_dedupes(monkeypatch):
    from services.notifications.inbox import ANNUAL_TAX_DESTINATION, MODULE_PAYROLL
    from services.payroll.notifications import queue_annual_tax_published_notification

    employee_id = uuid.uuid4()
    tax_code = uuid.uuid4()
    computation = SimpleNamespace(
        employee_user_id=employee_id,
        tax_year="2026-27",
        tax_computation_code=tax_code,
    )
    session = _FakeSession()
    first = queue_annual_tax_published_notification(session, computation, created_by=uuid.uuid4())
    assert first is not None
    # Legacy payroll notification row + unified inbox row.
    assert len(session.added) == 2
    payroll_row, inbox_row = session.added
    assert payroll_row.notification_type == "annual_tax_computation_published"
    assert payroll_row.user_id == employee_id
    assert inbox_row.module == MODULE_PAYROLL
    assert inbox_row.recipient_user_id == employee_id
    assert inbox_row.resource_key == f"annual_tax_computation_published:{tax_code}"
    assert inbox_row.destination == ANNUAL_TAX_DESTINATION
    assert "Form 16" not in inbox_row.body

    # Retry with duplicate resource_key must not add a second inbox row.
    # Legacy payroll row succeeds; unified inbox hits the dedupe unique index.
    class _TaxSession(_FakeSession):
        def add(self, row):
            if getattr(row, "resource_key", None) and not self._failed:
                self._failed = True
                raise _dedupe_integrity_error()
            self.added.append(row)

    dedupe_session = _TaxSession()
    queue_annual_tax_published_notification(dedupe_session, computation, created_by=uuid.uuid4())
    inbox_rows = [row for row in dedupe_session.added if getattr(row, "resource_key", None)]
    assert inbox_rows == []
    assert any(
        getattr(row, "notification_type", None) == "annual_tax_computation_published"
        and not getattr(row, "resource_key", None)
        for row in dedupe_session.added
    )
