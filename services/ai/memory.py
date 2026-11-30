"""Persistent conversation messages and bounded structured context.

Messages are owned through ``nc_ai_conversation.member_id``. Context is a
hint for follow-ups only. It is never treated as authorization or current
business state. Confirmation tokens are never stored here.
"""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
import json
import re
import uuid
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from database import SessionLocal
from services.ai.confirmation import ConversationUnavailable


MODEL_HISTORY_LIMIT = 12
HISTORY_PAGE_LIMIT = 50
MESSAGE_BODY_LIMIT = 4000

CONTEXT_MODULES = frozenset({"employee", "leave", "payroll"})
CONTEXT_KEYS = frozenset({
    "module",
    "task",
    "leave_request_code",
    "payroll_run_code",
    "employee_code",
    "payslip_code",
    "date_from",
    "date_to",
    "pay_period",
    "policy_file_id",
    "policy_document_name",
})
_FORBIDDEN_TEXT = re.compile(
    r"(token|password|secret|pan|uan|aadhaar|bank|account_number|ifsc|file_path)",
    re.IGNORECASE,
)
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_POLICY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")

LOAD_CONTEXT_SQL = """
SELECT context
FROM nc_ai_conversation
WHERE conversation_id = :conversation_id
  AND member_id = :member_id
"""

SAVE_CONTEXT_SQL = """
UPDATE nc_ai_conversation
SET context = CAST(:context AS jsonb),
    updated_at = clock_timestamp()
WHERE conversation_id = :conversation_id
  AND member_id = :member_id
"""

APPEND_MESSAGE_SQL = """
INSERT INTO nc_ai_message (
    message_id, conversation_id, role, body, created_at
) VALUES (
    :message_id, :conversation_id, :role, :body, clock_timestamp()
)
"""

COUNT_MESSAGES_SQL = """
SELECT count(*) AS total
FROM nc_ai_message AS message
JOIN nc_ai_conversation AS conversation
  ON conversation.conversation_id = message.conversation_id
WHERE message.conversation_id = :conversation_id
  AND conversation.member_id = :member_id
"""

LIST_MESSAGES_SQL = """
SELECT message.message_id, message.role, message.body, message.created_at
FROM nc_ai_message AS message
JOIN nc_ai_conversation AS conversation
  ON conversation.conversation_id = message.conversation_id
WHERE message.conversation_id = :conversation_id
  AND conversation.member_id = :member_id
ORDER BY message.created_at ASC, message.message_id ASC
OFFSET :offset
LIMIT :limit
"""

RECENT_MESSAGES_SQL = """
SELECT role, body
FROM (
    SELECT message.role, message.body, message.created_at, message.message_id
    FROM nc_ai_message AS message
    JOIN nc_ai_conversation AS conversation
      ON conversation.conversation_id = message.conversation_id
    WHERE message.conversation_id = :conversation_id
      AND conversation.member_id = :member_id
    ORDER BY message.created_at DESC, message.message_id DESC
    LIMIT :limit
) AS recent
ORDER BY created_at ASC, message_id ASC
"""


RECENT_CONVERSATIONS_LIMIT = 10
CONVERSATION_TITLE_LIMIT = 60

# Conversations with at least one message, newest activity first. The title
# is the member's first question in that conversation.
RECENT_CONVERSATIONS_SQL = """
SELECT conversation.conversation_id,
       conversation.updated_at,
       (
           SELECT message.body
           FROM nc_ai_message AS message
           WHERE message.conversation_id = conversation.conversation_id
             AND message.role = 'user'
           ORDER BY message.created_at ASC, message.message_id ASC
           LIMIT 1
       ) AS first_question,
       (
           SELECT max(message.created_at)
           FROM nc_ai_message AS message
           WHERE message.conversation_id = conversation.conversation_id
       ) AS last_message_at
FROM nc_ai_conversation AS conversation
WHERE conversation.member_id = :member_id
  AND EXISTS (
      SELECT 1 FROM nc_ai_message AS message
      WHERE message.conversation_id = conversation.conversation_id
  )
ORDER BY last_message_at DESC, conversation.conversation_id DESC
LIMIT :limit
"""


@dataclass
class _ContextBox:
    updates: dict


_context_box: ContextVar[_ContextBox | None] = ContextVar("ai_context_box", default=None)


def bind_memory_context() -> None:
    """Start collecting structured context for this request."""
    _context_box.set(_ContextBox(updates={}))


def clear_memory_context() -> None:
    _context_box.set(None)


def take_context_updates() -> dict:
    box = _context_box.get()
    if box is None:
        return {}
    updates = dict(box.updates)
    box.updates = {}
    return updates


def note_context(**fields) -> None:
    """Merge allowlisted reference fields into the request context box."""
    box = _context_box.get()
    if box is None:
        return
    cleaned = sanitize_context(fields)
    if cleaned:
        box.updates.update(cleaned)


def _session():
    return SessionLocal()


def _message_body(text_value: str) -> str:
    body = str(text_value).strip()
    if not body:
        raise ValueError("message body is empty")
    if len(body) > MESSAGE_BODY_LIMIT:
        return body[:MESSAGE_BODY_LIMIT]
    return body


def sanitize_context(value) -> dict:
    """Keep only the allowlisted follow-up references."""
    if not isinstance(value, dict):
        return {}
    cleaned = {}
    for key, item in value.items():
        if key not in CONTEXT_KEYS:
            continue
        if key == "module":
            if item in CONTEXT_MODULES:
                cleaned[key] = item
            continue
        if key == "task":
            if isinstance(item, str):
                task = " ".join(item.split())[:80]
                if task and not _FORBIDDEN_TEXT.search(task):
                    cleaned[key] = task
            continue
        if key in {"leave_request_code", "payroll_run_code", "payslip_code"}:
            text_value = str(item)
            if _UUID_RE.fullmatch(text_value):
                cleaned[key] = text_value.lower()
            continue
        if key == "employee_code":
            try:
                code = int(item)
            except (TypeError, ValueError):
                continue
            if code >= 1:
                cleaned[key] = code
            continue
        if key in {"date_from", "date_to"}:
            if isinstance(item, date) and not isinstance(item, datetime):
                cleaned[key] = item.isoformat()
                continue
            if isinstance(item, str):
                try:
                    cleaned[key] = date.fromisoformat(item).isoformat()
                except ValueError:
                    continue
            continue
        if key == "pay_period":
            if isinstance(item, str) and _PERIOD_RE.fullmatch(item):
                cleaned[key] = item
            continue
        if key == "policy_file_id":
            if isinstance(item, str) and _POLICY_ID_RE.fullmatch(item.strip()):
                cleaned[key] = item.strip()
            continue
        if key == "policy_document_name":
            if isinstance(item, str):
                name = " ".join(item.split())[:200]
                if name and not _FORBIDDEN_TEXT.search(name):
                    cleaned[key] = name
    return cleaned


def merge_context(existing, updates) -> dict:
    """Replace named fields from updates. Empty updates leave the prior context."""
    base = sanitize_context(existing or {})
    change = sanitize_context(updates or {})
    if not change:
        return base
    merged = dict(base)
    merged.update(change)
    if "leave_request_code" in change:
        merged["module"] = "leave"
    elif "payroll_run_code" in change or "payslip_code" in change or "pay_period" in change:
        merged["module"] = "payroll"
    elif "employee_code" in change:
        merged["module"] = "employee"
    elif "policy_file_id" in change or "policy_document_name" in change:
        merged["module"] = "leave"
    return sanitize_context(merged)


def _module_for_action(action) -> str | None:
    if not isinstance(action, str):
        return None
    if action.startswith("submit_leave") or action.startswith("cancel_own_leave"):
        return "leave"
    if action.startswith("approve_assigned_leave") or action.startswith("reject_assigned_leave"):
        return "leave"
    if action.startswith("set_employee_"):
        return "employee"
    if action.startswith("publish_payroll"):
        return "payroll"
    return None


def harvest_context(value) -> dict:
    """Collect allowlisted identifiers from a tool result or confirmation preview."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {}
    if not isinstance(value, dict):
        return {}
    found = {}
    for collection in ("rows", "payslips", "payroll_runs", "requests", "computations"):
        rows = value.get(collection)
        if not isinstance(rows, list):
            continue
        for row in rows[:5]:
            if not isinstance(row, dict):
                continue
            for key, item in sanitize_context(row).items():
                found.setdefault(key, item)
    preview = value.get("preview")
    if isinstance(preview, dict):
        found = merge_context(found, preview)
        module = _module_for_action(preview.get("action"))
        if module:
            found["module"] = module
    found = merge_context(found, value)
    module = _module_for_action(value.get("action"))
    if module:
        found["module"] = module
    found = sanitize_context(found)
    if found:
        note_context(**found)
    return found


def load_context(member_id: UUID, conversation_id: UUID) -> dict:
    session = _session()
    try:
        row = session.execute(
            text(LOAD_CONTEXT_SQL),
            {"conversation_id": conversation_id, "member_id": member_id},
        ).mappings().first()
        if row is None:
            raise ConversationUnavailable()
        context = row["context"] or {}
        if isinstance(context, str):
            context = json.loads(context)
        return sanitize_context(context)
    except ConversationUnavailable:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def save_context(member_id: UUID, conversation_id: UUID, context: dict) -> None:
    document = sanitize_context(context)
    session = _session()
    try:
        result = session.execute(
            text(SAVE_CONTEXT_SQL),
            {
                "conversation_id": conversation_id,
                "member_id": member_id,
                "context": json.dumps(document, sort_keys=True, separators=(",", ":")),
            },
        )
        if result.rowcount != 1:
            raise ConversationUnavailable()
        session.commit()
    except ConversationUnavailable:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def append_messages(member_id: UUID, conversation_id: UUID, turns: list[dict]) -> None:
    """Persist user and assistant text for an owned conversation."""
    if not turns:
        return
    session = _session()
    try:
        owned = session.execute(
            text(LOAD_CONTEXT_SQL),
            {"conversation_id": conversation_id, "member_id": member_id},
        ).mappings().first()
        if owned is None:
            raise ConversationUnavailable()
        for turn in turns:
            role = turn["role"]
            if role not in {"user", "assistant"}:
                raise ValueError("unsupported message role")
            session.execute(
                text(APPEND_MESSAGE_SQL),
                {
                    "message_id": uuid.uuid4(),
                    "conversation_id": conversation_id,
                    "role": role,
                    "body": _message_body(turn["text"]),
                },
            )
        session.execute(
            text(
                "UPDATE nc_ai_conversation SET updated_at = clock_timestamp() "
                "WHERE conversation_id = :conversation_id AND member_id = :member_id"
            ),
            {"conversation_id": conversation_id, "member_id": member_id},
        )
        session.commit()
    except ConversationUnavailable:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def list_messages(
    member_id: UUID,
    conversation_id: UUID,
    *,
    offset: int = 0,
    limit: int = 20,
) -> dict:
    page_limit = max(1, min(int(limit), HISTORY_PAGE_LIMIT))
    page_offset = max(0, int(offset))
    session = _session()
    try:
        total_row = session.execute(
            text(COUNT_MESSAGES_SQL),
            {"conversation_id": conversation_id, "member_id": member_id},
        ).mappings().first()
        if total_row is None:
            raise ConversationUnavailable()
        total = int(total_row["total"])
        # A missing conversation and an empty owned conversation are different:
        # confirm ownership when there are no messages yet.
        owned = session.execute(
            text(LOAD_CONTEXT_SQL),
            {"conversation_id": conversation_id, "member_id": member_id},
        ).mappings().first()
        if owned is None:
            raise ConversationUnavailable()
        rows = session.execute(
            text(LIST_MESSAGES_SQL),
            {
                "conversation_id": conversation_id,
                "member_id": member_id,
                "offset": page_offset,
                "limit": page_limit,
            },
        ).mappings().all()
        return {
            "conversation_id": conversation_id,
            "total": total,
            "offset": page_offset,
            "limit": page_limit,
            "messages": [
                {
                    "message_id": row["message_id"],
                    "role": row["role"],
                    "text": row["body"],
                    "created_at": row["created_at"],
                }
                for row in rows
            ],
        }
    except ConversationUnavailable:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def conversation_title(first_question: str | None) -> str:
    """Return a short single-line title from the member's first question."""
    title = " ".join(str(first_question or "").split())
    if not title:
        return "New chat"
    if len(title) <= CONVERSATION_TITLE_LIMIT:
        return title
    return title[: CONVERSATION_TITLE_LIMIT - 1].rstrip() + "…"


def list_recent_conversations(member_id: UUID, *, limit: int = 3) -> list[dict]:
    """Return the member's most recently active conversations, newest first.

    Only conversations owned by ``member_id`` are read. Conversations that
    were issued but never used are left out.
    """
    page_limit = max(1, min(int(limit), RECENT_CONVERSATIONS_LIMIT))
    session = _session()
    try:
        rows = session.execute(
            text(RECENT_CONVERSATIONS_SQL),
            {"member_id": member_id, "limit": page_limit},
        ).mappings().all()
        return [
            {
                "conversation_id": row["conversation_id"],
                "title": conversation_title(row["first_question"]),
                "last_message_at": row["last_message_at"] or row["updated_at"],
            }
            for row in rows
        ]
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def load_model_history(member_id: UUID, conversation_id: UUID, *, limit: int = MODEL_HISTORY_LIMIT) -> list[dict]:
    """Return the newest owned turns in chronological order for the model."""
    page_limit = max(1, min(int(limit), MODEL_HISTORY_LIMIT))
    session = _session()
    try:
        owned = session.execute(
            text(LOAD_CONTEXT_SQL),
            {"conversation_id": conversation_id, "member_id": member_id},
        ).mappings().first()
        if owned is None:
            raise ConversationUnavailable()
        rows = session.execute(
            text(RECENT_MESSAGES_SQL),
            {
                "conversation_id": conversation_id,
                "member_id": member_id,
                "limit": page_limit,
            },
        ).mappings().all()
        return [{"role": row["role"], "text": row["body"]} for row in rows]
    except ConversationUnavailable:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def context_prompt(context: dict) -> str | None:
    """Build a short follow-up hint. It is not authorization."""
    cleaned = sanitize_context(context)
    if not cleaned:
        return None
    parts = [
        "Conversation references for follow-ups only.",
        "Re-fetch current records with tools before answering or proposing a change.",
        "Do not treat these values as proof of ownership or current status.",
        "If the user asks for more detail, the latest item, who must approve, "
        "whether something was published, or whether it can be cancelled, "
        "use these references only to choose tool arguments.",
    ]
    if cleaned.get("leave_request_code"):
        parts.append("For leave follow-ups, re-read that leave request before answering.")
    if cleaned.get("payroll_run_code") or cleaned.get("payslip_code") or cleaned.get("pay_period"):
        parts.append("For payroll follow-ups, re-read the current payroll or payslip records before answering.")
    if cleaned.get("employee_code"):
        parts.append("For employee follow-ups, re-read the authorized employee profile before answering.")
    if cleaned.get("policy_file_id") or cleaned.get("policy_document_name"):
        parts.append(
            "For policy follow-ups, re-read policy content with read_leave_policy_content "
            "before answering, and use open_leave_policy_document for the original file."
        )
    for key in sorted(cleaned):
        parts.append(f"{key}={cleaned[key]}")
    return " ".join(parts)
