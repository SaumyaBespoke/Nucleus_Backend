"""Database-backed leave-policy helpers for the unified assistant.

Employee and manager policy questions use the master policy synchronized
from Google Drive into PostgreSQL. Original document viewing and downloading
continue through the authenticated policy-document service.

These helpers do not determine leave entitlements or balances. A
request-scoped cache avoids reconstructing the same synchronized policy
multiple times in one assistant turn.
"""

from contextvars import ContextVar
import re
from models.leave_policy_document import nc_leave_policy_document
from uuid import UUID

from services.ai.memory import note_context
from services.leave.policy_document_service import (
    PolicyDocumentDetail,
    PolicyDocumentNotFound,
    PolicyPassage,
    policy_document_download_path,
    policy_document_text_path,
    policy_document_view_path,
)


POLICY_CONTENT_CHAR_LIMIT = 50000
_TOKEN = re.compile(r"[a-z0-9]{3,}", re.IGNORECASE)
_TABLE_QUESTION = re.compile(
    r"\b(table|tables|annexure|annexures|entitlement|entitlements|"
    r"accrual|allotment|leave\s+type|matrix)\b",
    re.IGNORECASE,
)
_cache: ContextVar[dict[tuple[str, str | None], PolicyDocumentDetail] | None] = ContextVar(
    "ai_policy_document_cache",
    default=None,
)
_followup: ContextVar[dict | None] = ContextVar("ai_policy_followup", default=None)


def bind_policy_cache(conversation_context: dict | None = None) -> None:
    _cache.set({})
    preferred = {}
    if isinstance(conversation_context, dict):
        file_id = conversation_context.get("policy_file_id")
        if isinstance(file_id, str) and file_id.strip():
            preferred["policy_file_id"] = file_id.strip()
    _followup.set(preferred)


def clear_policy_cache() -> None:
    _cache.set(None)
    _followup.set(None)


def _request_cache() -> dict[tuple[str, str | None], PolicyDocumentDetail]:
    store = _cache.get()
    if store is None:
        store = {}
        _cache.set(store)
    return store


def _remember(detail: PolicyDocumentDetail) -> None:
    note_context(
        module="leave",
        task="policy",
        policy_file_id=detail.file_id,
        policy_document_name=detail.name,
    )
    current = dict(_followup.get() or {})
    current["policy_file_id"] = detail.file_id
    _followup.set(current)


def _passage_view(passage: PolicyPassage) -> dict:
    view = {"text": passage.text}
    if passage.page is not None:
        view["page"] = passage.page
    if passage.section is not None:
        view["section"] = passage.section
    return view


def _is_table_section(passage: PolicyPassage) -> bool:
    section = passage.section or ""
    return isinstance(section, str) and section.startswith("table-")


def _score_passage(passage: PolicyPassage, terms: set[str], *, table_focus: bool) -> int:
    words = set(_TOKEN.findall(passage.text.casefold()))
    score = len(terms & words) if terms else 0
    if table_focus:
        if _is_table_section(passage):
            score += 8
        if re.search(r"annexure|leave\s*type|entitlement|accrual", passage.text, re.I):
            score += 3
        # Prefer compact structured rows over long linearized page dumps.
        if _is_table_section(passage):
            score += 2
        elif len(passage.text) > 3500:
            score -= 1
    return score


def _select_passages(
    detail: PolicyDocumentDetail,
    question: str | None,
) -> tuple[list[dict], bool, list[dict]]:
    """Return selected passage views, truncation flag, and omitted page/section refs."""

    passages = list(detail.passages)
    if not passages and detail.text.strip():
        passages = [PolicyPassage(text=detail.text.strip())]
    terms = set(_TOKEN.findall((question or "").casefold()))
    table_focus = bool(question and _TABLE_QUESTION.search(question))
    if terms or table_focus:
        ranked = sorted(
            passages,
            key=lambda passage: (
                _score_passage(passage, terms, table_focus=table_focus),
                1 if _is_table_section(passage) and table_focus else 0,
                -len(passage.text) if table_focus else len(passage.text),
            ),
            reverse=True,
        )
        selected = [
            passage
            for passage in ranked
            if _score_passage(passage, terms, table_focus=table_focus) > 0
        ]
        if not selected:
            selected = ranked if table_focus else passages
    else:
        selected = passages
    views = []
    omitted: list[dict] = []
    used = 0
    truncated = False
    for passage in selected:
        item = _passage_view(passage)
        size = len(item["text"])
        if used and used + size > POLICY_CONTENT_CHAR_LIMIT:
            truncated = True
            omitted.append(_passage_ref(passage))
            continue
        if size > POLICY_CONTENT_CHAR_LIMIT and not views:
            item = dict(item)
            item["text"] = item["text"][:POLICY_CONTENT_CHAR_LIMIT]
            item["truncated"] = True
            views.append(item)
            truncated = True
            omitted.append({
                **_passage_ref(passage),
                "reason": "passage_exceeded_char_limit",
            })
            break
        views.append(item)
        used += size
    if truncated:
        # Collect remaining unselected tail refs when we broke early on hard truncate.
        pass
    return views, truncated, omitted


def _passage_ref(passage: PolicyPassage) -> dict:
    ref = {}
    if passage.page is not None:
        ref["page"] = passage.page
    if passage.section is not None:
        ref["section"] = passage.section
    return ref


def _policy_guidance(*, structure_uncertain: bool, truncated: bool) -> str:
    parts = [
        "Answer only from these passages.",
        "Quote the document name and page or section when possible.",
        "Give a definite answer (Yes / No / the exact rule) and quote the section number.",
        "If the passages do not state the answer, reply exactly: "
        "'This is not covered in the HR policy document.' Do not guess or suggest alternatives.",
        "Do not invent leave entitlements, accrual, carry-forward, or eligibility rules.",
        "State a numeric leave entitlement only when the same passage clearly associates "
        "the leave type label with that number (for example in one Markdown table row).",
        "If a table looks fragmented, columns are unclear, or a label and value are not "
        "clearly paired, abstain from stating numbers. Say the extracted table is ambiguous "
        "and direct the user to open_leave_policy_document for the original policy file.",
    ]
    if structure_uncertain:
        parts.append(
            "structure_uncertain is true: PDF table layout could not be recovered reliably. "
            "Do not guess entitlement figures from garbled text."
        )
    if truncated:
        parts.append(
            "truncated is true: some passages were omitted for length. "
            "Do not claim you reviewed omitted pages or sections."
        )
    return " ".join(parts)


def _followup_file_id() -> str | None:
    current = _followup.get() or {}
    file_id = current.get("policy_file_id")
    return file_id if isinstance(file_id, str) and file_id.strip() else None



def _active_policy_record(session):
    """Return the currently synchronized master policy, if available."""
    return (
        session.query(nc_leave_policy_document)
        .filter(nc_leave_policy_document.singleton_key == 1)
        .one_or_none()
    )


def _record_modified_at(record) -> str | None:
    value = record.drive_modified_at
    return value.isoformat() if value is not None else None


def _detail_from_record(record) -> PolicyDocumentDetail:
    """Convert the synchronized database record into the existing QA format."""
    passages = tuple(
        PolicyPassage(
            text=item["text"],
            page=item.get("page"),
            section=item.get("section"),
        )
        for item in (record.passages or [])
        if isinstance(item, dict) and isinstance(item.get("text"), str)
    )

    return PolicyDocumentDetail(
        file_id=record.drive_file_id,
        name=record.document_name,
        mime_type=record.mime_type,
        modified_at=_record_modified_at(record),
        text=record.extracted_text or "",
        passages=passages,
        structure_uncertain=bool(record.structure_uncertain),
    )


def resolve_policy_file_id(
    session,
    member_id: UUID,
    file_id: str | None,
    gateway=None,
) -> str:
    """Resolve the single synchronized master policy document."""

    record = _active_policy_record(session)
    if record is None:
        raise PolicyDocumentNotFound(
            "No synchronized master leave policy is available. "
            "Please contact HR Admin."
        )

    # There is exactly one master policy. A file id the model guessed or remembered
    # from an older version must not block the answer: always read the current master.
    return record.drive_file_id


def load_policy_detail(
    session,
    member_id: UUID,
    file_id: str,
    gateway=None,
) -> PolicyDocumentDetail:
    """Load the synchronized policy from PostgreSQL, not Google Drive."""

    record = _active_policy_record(session)

    if record is None or record.drive_file_id != file_id:
        raise PolicyDocumentNotFound(
            "The synchronized master leave policy is not available."
        )

    detail = _detail_from_record(record)

    cache_key = (
        detail.file_id,
        record.synced_at.isoformat() if record.synced_at else None,
    )
    store = _request_cache()

    cached = store.get(cache_key)
    if cached is not None:
        return cached

    for key in list(store):
        if key[0] == detail.file_id:
            store.pop(key, None)

    store[cache_key] = detail
    return detail


def policy_content_result(
    session,
    member_id: UUID,
    *,
    file_id: str | None = None,
    question: str | None = None,
    gateway=None,
) -> dict:
    """Return relevant passages from the synchronized master policy."""

    chosen = resolve_policy_file_id(
        session,
        member_id,
        file_id,
    )
    detail = load_policy_detail(
        session,
        member_id,
        chosen,
    )

    passages, truncated, omitted = _select_passages(detail, question)
    _remember(detail)

    structure_uncertain = bool(
        getattr(detail, "structure_uncertain", False)
    )

    result = {
        "file_id": detail.file_id,
        "name": detail.name,
        "mime_type": detail.mime_type,
        "modified_at": detail.modified_at,
        "question": question,
        "passages": passages,
        "truncated": truncated,
        "structure_uncertain": structure_uncertain,
        "guidance": _policy_guidance(
            structure_uncertain=structure_uncertain,
            truncated=truncated,
        ),
    }

    if truncated and omitted:
        result["omitted_passage_refs"] = omitted

    return result


def policy_open_result(
    session,
    member_id: UUID,
    *,
    file_id: str | None = None,
    gateway=None,
) -> dict:
    """Return authenticated paths to the original synchronized Drive file."""

    chosen = resolve_policy_file_id(
        session,
        member_id,
        file_id,
    )

    record = _active_policy_record(session)
    if record is None:
        raise PolicyDocumentNotFound(
            "The synchronized master leave policy is not available."
        )

    detail = _detail_from_record(record)
    _remember(detail)

    return {
        "file_id": record.drive_file_id,
        "name": record.document_name,
        "mime_type": record.mime_type,
        "modified_at": _record_modified_at(record),
        "view_path": policy_document_view_path(chosen),
        "download_path": policy_document_download_path(chosen),
        "text_path": policy_document_text_path(chosen),
        "access": (
            "Open view_path or download_path with an authenticated Nucleus "
            "session that is allowed to read leave policy documents. "
            "Those paths return the original file. text_path returns extracted text only."
        ),
    }


def available_policy_documents(
    session,
    member_id: UUID,
    gateway=None,
) -> list[dict]:
    """Return the synchronized master policy, if one exists."""

    record = _active_policy_record(session)

    if record is None:
        return []

    detail = _detail_from_record(record)
    _remember(detail)

    return [
        {
            "file_id": record.drive_file_id,
            "name": record.document_name,
            "mime_type": record.mime_type,
            "modified_at": _record_modified_at(record),
            "synced_at": (
                record.synced_at.isoformat()
                if record.synced_at
                else None
            ),
        }
    ]
