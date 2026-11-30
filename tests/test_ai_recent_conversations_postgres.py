"""Recent chats for the sidebar: owner-only, newest first, three by default.

Runs on nucleus_payroll_validation (migrated to head). Every row this test
creates is deleted afterwards.
"""

import os
import time
import uuid
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from services.ai.confirmation import ensure_conversation
from services.ai.memory import (
    append_messages,
    conversation_title,
    list_recent_conversations,
)

ALLOWED_DATABASE = "nucleus_payroll_validation"


@pytest.fixture(scope="module")
def factory():
    url = os.environ.get("PAYROLL_VALIDATION_DATABASE_URL", "").strip()
    if urlparse(url).path.lstrip("/").split("/")[0] != ALLOWED_DATABASE:
        pytest.fail("PAYROLL_VALIDATION_DATABASE_URL must name nucleus_payroll_validation.", pytrace=False)
    engine = create_engine(url)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == ALLOWED_DATABASE
    yield sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def members(factory, monkeypatch):
    monkeypatch.setattr("services.ai.confirmation.SessionLocal", factory)
    monkeypatch.setattr("services.ai.memory.SessionLocal", factory)
    created = []

    def make():
        member_id = uuid.uuid4()
        session = factory()
        try:
            code = session.execute(text("SELECT coalesce(min(user_code), 0) - 1 - :n FROM nc_user"),
                                   {"n": len(created)}).scalar_one()
            session.execute(
                text('INSERT INTO nc_user (user_id, user_code, "accessLevel", deleted, status) '
                     "VALUES (:user_id, :user_code, 1, false, 1)"),
                {"user_id": member_id, "user_code": code},
            )
            session.commit()
        finally:
            session.close()
        created.append(member_id)
        return member_id

    yield make
    session = factory()
    try:
        for member_id in created:
            params = {"member_id": member_id}
            session.execute(text(
                "DELETE FROM nc_ai_message WHERE conversation_id IN "
                "(SELECT conversation_id FROM nc_ai_conversation WHERE member_id = :member_id)"), params)
            session.execute(text("DELETE FROM nc_ai_conversation WHERE member_id = :member_id"), params)
            session.execute(text("DELETE FROM nc_user WHERE user_id = :member_id"), params)
        session.commit()
    finally:
        session.close()


def _chat(member_id, question: str) -> uuid.UUID:
    conversation_id = ensure_conversation(member_id, None)
    append_messages(member_id, conversation_id, [
        {"role": "user", "text": question},
        {"role": "assistant", "text": f"Answer to {question}"},
    ])
    time.sleep(0.01)
    return conversation_id


def test_three_most_recent_chats_newest_first(members):
    me = members()
    ids = [_chat(me, f"Question {n}") for n in range(5)]
    recent = list_recent_conversations(me)
    assert [row["conversation_id"] for row in recent] == [ids[4], ids[3], ids[2]]
    assert [row["title"] for row in recent] == ["Question 4", "Question 3", "Question 2"]
    assert all(row["last_message_at"] is not None for row in recent)


def test_reopened_chat_moves_to_the_top(members):
    me = members()
    first = _chat(me, "Leave balance for me")
    _chat(me, "HR policy for WFH")
    append_messages(me, first, [{"role": "user", "text": "And next month?"}])
    assert list_recent_conversations(me)[0]["conversation_id"] == first
    assert list_recent_conversations(me)[0]["title"] == "Leave balance for me"


def test_other_members_chats_and_empty_chats_are_not_listed(members):
    me, other = members(), members()
    _chat(other, "Someone else's question")
    ensure_conversation(me, None)  # issued but never used
    assert list_recent_conversations(me) == []
    mine = _chat(me, "Show my latest payslip")
    assert [row["conversation_id"] for row in list_recent_conversations(me)] == [mine]


def test_titles_are_single_line_and_bounded():
    assert conversation_title("  Show\nmy   latest payslip ") == "Show my latest payslip"
    long = conversation_title("x" * 200)
    assert len(long) == 60 and long.endswith("…")
    assert conversation_title(None) == "New chat"
