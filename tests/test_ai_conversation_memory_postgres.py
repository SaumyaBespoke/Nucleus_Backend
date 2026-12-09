"""PostgreSQL checks for persistent AI conversation memory.

The connection comes only from PAYROLL_VALIDATION_DATABASE_URL. These tests
refuse every other database name, including the application database.
"""

import os
import uuid
from urllib.parse import urlparse

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.ai.confirmation import ConversationUnavailable, ensure_conversation
from services.ai.memory import (
    append_messages,
    list_messages,
    load_context,
    load_model_history,
    merge_context,
    save_context,
)
from tests.test_ai_confirmation_postgres import _OwnedRows
from tests.test_ai_employee_mutation_postgres import _spare_code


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
        revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    if current != ALLOWED_DATABASE:
        engine.dispose()
        pytest.fail(
            "PostgreSQL connection is not nucleus_payroll_validation.",
            pytrace=False,
        )
    head = ScriptDirectory.from_config(
        Config(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alembic.ini"))
    ).get_current_head()
    if revision != head:
        engine.dispose()
        pytest.fail(
            f"nucleus_payroll_validation must be migrated to head ({head}); it is at {revision}.",
            pytrace=False,
        )
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield engine, factory
    engine.dispose()


def test_postgres_messages_persist_for_the_owner_only(database, monkeypatch):
    engine, factory = database
    monkeypatch.setattr("services.ai.confirmation.SessionLocal", factory)
    monkeypatch.setattr("services.ai.memory.SessionLocal", factory)
    with _OwnedRows(factory) as owned:
        other = uuid.uuid4()
        session = factory()
        try:
            session.execute(
                text(
                    'INSERT INTO nc_user (user_id, user_code, "accessLevel", deleted, status) '
                    "VALUES (:user_id, :user_code, 1, false, 1)"
                ),
                {
                    "user_id": other,
                    "user_code": _spare_code(session, "nc_user", "user_code"),
                },
            )
            owned.extra_members.append(other)
            session.commit()
        finally:
            session.close()

        append_messages(
            owned.member_id,
            owned.conversation_id,
            [
                {"role": "user", "text": "Show my leave request"},
                {"role": "assistant", "text": "Leave request details are ready."},
            ],
        )
        save_context(
            owned.member_id,
            owned.conversation_id,
            merge_context(
                {},
                {
                    "module": "leave",
                    "leave_request_code": str(uuid.uuid4()),
                    "token": "must-not-store",
                },
            ),
        )
        page = list_messages(owned.member_id, owned.conversation_id, offset=0, limit=10)
        recent = load_model_history(owned.member_id, owned.conversation_id, limit=12)
        context = load_context(owned.member_id, owned.conversation_id)

        assert page["total"] == 2
        assert [item["text"] for item in page["messages"]] == [
            "Show my leave request",
            "Leave request details are ready.",
        ]
        assert recent == [
            {"role": "user", "text": "Show my leave request"},
            {"role": "assistant", "text": "Leave request details are ready."},
        ]
        assert context["module"] == "leave"
        assert "leave_request_code" in context
        assert "token" not in context

        with engine.connect() as connection:
            bodies = connection.execute(
                text(
                    "SELECT body FROM nc_ai_message WHERE conversation_id = :conversation_id "
                    "ORDER BY created_at"
                ),
                {"conversation_id": owned.conversation_id},
            ).scalars().all()
            stored_context = connection.execute(
                text(
                    "SELECT context FROM nc_ai_conversation "
                    "WHERE conversation_id = :conversation_id"
                ),
                {"conversation_id": owned.conversation_id},
            ).scalar_one()
        assert bodies == [
            "Show my leave request",
            "Leave request details are ready.",
        ]
        assert "token" not in str(bodies)
        assert "token" not in str(stored_context)

        with pytest.raises(ConversationUnavailable):
            list_messages(other, owned.conversation_id)
        with pytest.raises(ConversationUnavailable):
            load_model_history(other, owned.conversation_id)
        with pytest.raises(ConversationUnavailable):
            load_context(other, owned.conversation_id)
        with pytest.raises(ConversationUnavailable):
            append_messages(
                other,
                owned.conversation_id,
                [{"role": "user", "text": "injected"}],
            )


def test_postgres_history_pagination_and_model_bounds(database, monkeypatch):
    engine, factory = database
    monkeypatch.setattr("services.ai.memory.SessionLocal", factory)
    with _OwnedRows(factory) as owned:
        turns = []
        for index in range(15):
            turns.append({"role": "user", "text": f"user-{index}"})
            turns.append({"role": "assistant", "text": f"assistant-{index}"})
        append_messages(owned.member_id, owned.conversation_id, turns)
        page = list_messages(owned.member_id, owned.conversation_id, offset=28, limit=5)
        recent = load_model_history(owned.member_id, owned.conversation_id, limit=12)
        assert page["total"] == 30
        assert [item["text"] for item in page["messages"]] == [
            "user-14",
            "assistant-14",
        ]
        assert len(recent) == 12
        assert recent[0]["text"] == "user-9"
        assert recent[-1]["text"] == "assistant-14"


def test_postgres_new_conversation_keeps_prior_confirmation_binding(database, monkeypatch):
    engine, factory = database
    monkeypatch.setattr("services.ai.confirmation.SessionLocal", factory)
    monkeypatch.setattr("services.ai.memory.SessionLocal", factory)
    with _OwnedRows(factory) as owned:
        issued = ensure_conversation(owned.member_id, None)
        session = factory()
        try:
            session.execute(
                text(
                    "INSERT INTO nc_ai_confirmation ("
                    "confirmation_id, token_hash, member_id, conversation_id, tool_name, "
                    "argument_hash, argument_document, created_at, expires_at, status, consumed_at"
                    ") VALUES ("
                    ":confirmation_id, :token_hash, :member_id, :conversation_id, 'submit_leave_request', "
                    ":argument_hash, CAST(:argument_document AS jsonb), "
                    "clock_timestamp(), clock_timestamp() + interval '300 seconds', 'pending', NULL)"
                ),
                {
                    "confirmation_id": uuid.uuid4(),
                    "token_hash": b"\x33" * 32,
                    "member_id": owned.member_id,
                    "conversation_id": owned.conversation_id,
                    "argument_hash": b"\x44" * 32,
                    "argument_document": '{"type_code":"EL"}',
                },
            )
            session.commit()
        finally:
            session.close()
        assert issued != owned.conversation_id
        with engine.connect() as connection:
            bound = connection.execute(
                text(
                    "SELECT conversation_id FROM nc_ai_confirmation "
                    "WHERE token_hash = :token_hash"
                ),
                {"token_hash": b"\x33" * 32},
            ).scalar_one()
            count = connection.execute(
                text(
                    "SELECT count(*) FROM nc_ai_conversation WHERE member_id = :member_id"
                ),
                {"member_id": owned.member_id},
            ).scalar_one()
        assert bound == owned.conversation_id
        assert count == 2
        # Clean the extra conversation created by ensure_conversation.
        cleanup = factory()
        try:
            cleanup.execute(
                text("DELETE FROM nc_ai_message WHERE conversation_id = :conversation_id"),
                {"conversation_id": issued},
            )
            cleanup.execute(
                text("DELETE FROM nc_ai_conversation WHERE conversation_id = :conversation_id"),
                {"conversation_id": issued},
            )
            cleanup.commit()
        finally:
            cleanup.close()
