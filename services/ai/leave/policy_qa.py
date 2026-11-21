"""Policy document helpers for the unified assistant.

These helpers reuse the LMS Google Drive policy service. They do not invent
entitlements or leave balances. A request-scoped cache avoids downloading the
same Drive version twice in one assistant turn.
"""

from contextvars import ContextVar
import re
from uuid import UUID

from services.ai.memory import note_context
from services.leave.policy_document_service import (
    PolicyDocumentDetail,
    PolicyDocumentError,
    PolicyDocumentNotFound,
    PolicyPassage,
    list_policy_documents,
    policy_document_download_path,
    policy_document_text_path,
    policy_document_view_path,
    read_policy_document_detail,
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
        "If the passages do not state the answer, say the document does not contain it.",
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


def resolve_policy_file_id(session, member_id: UUID, file_id: str | None, gateway=None) -> str:
    """Return one authorized file id, or raise when the choice is ambiguous."""

    documents = list_policy_documents(session, member_id, gateway=gateway)
    if file_id:
        chosen = file_id.strip()
        if any(item.file_id == chosen for item in documents):
            return chosen
        raise PolicyDocumentNotFound("policy document does not exist")
    if not documents:
        raise PolicyDocumentNotFound("policy document does not exist")
    if len(documents) == 1:
        return documents[0].file_id
    remembered = _followup_file_id()
    if remembered and any(item.file_id == remembered for item in documents):
        return remembered
    preferred = [
        item for item in documents
        if "leave" in item.name.casefold() or "policy" in item.name.casefold()
    ]
    if len(preferred) == 1:
        return preferred[0].file_id
    raise PolicyDocumentError(
        "multiple policy documents are available; choose a file_id"
    )


def load_policy_detail(
    session,
    member_id: UUID,
    file_id: str,
    gateway=None,
) -> PolicyDocumentDetail:
    """Load one document, reusing the same Drive version within this request."""

    listed = {
        item.file_id: item
        for item in list_policy_documents(session, member_id, gateway=gateway)
    }
    meta = listed.get(file_id)
    if meta is None:
        raise PolicyDocumentNotFound("policy document does not exist")
    cache_key = (file_id, meta.modified_at)
    store = _request_cache()
    cached = store.get(cache_key)
    if cached is not None:
        return cached
    detail = read_policy_document_detail(
        session,
        member_id,
        file_id,
        gateway=gateway,
    )
    # Drop older versions of the same file from this request cache.
    for key in list(store):
        if key[0] == file_id:
            store.pop(key, None)
    store[(detail.file_id, detail.modified_at)] = detail
    return detail


def policy_content_result(
    session,
    member_id: UUID,
    *,
    file_id: str | None = None,
    question: str | None = None,
    gateway=None,
) -> dict:
    """Return extracted policy passages for the model to answer from."""

    chosen = resolve_policy_file_id(session, member_id, file_id, gateway=gateway)
    detail = load_policy_detail(session, member_id, chosen, gateway=gateway)
    passages, truncated, omitted = _select_passages(detail, question)
    _remember(detail)
    structure_uncertain = bool(getattr(detail, "structure_uncertain", False))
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
    """Return an authenticated Nucleus path for viewing the original document."""

    chosen = resolve_policy_file_id(session, member_id, file_id, gateway=gateway)
    documents = {
        item.file_id: item
        for item in list_policy_documents(session, member_id, gateway=gateway)
    }
    document = documents[chosen]
    _remember(
        PolicyDocumentDetail(
            file_id=document.file_id,
            name=document.name,
            mime_type=document.mime_type,
            modified_at=document.modified_at,
            text="",
            passages=(),
        )
    )
    return {
        "file_id": document.file_id,
        "name": document.name,
        "mime_type": document.mime_type,
        "modified_at": document.modified_at,
        "view_path": policy_document_view_path(document.file_id),
        "download_path": policy_document_download_path(document.file_id),
        "text_path": policy_document_text_path(document.file_id),
        "access": (
            "Open view_path or download_path with an authenticated Nucleus "
            "session that is allowed to read leave policy documents. "
            "Those paths return the original file. text_path returns extracted text only."
        ),
    }


def available_policy_documents(session, member_id: UUID, gateway=None) -> list[dict]:
    documents = list_policy_documents(session, member_id, gateway=gateway)
    if len(documents) == 1:
        _remember(
            PolicyDocumentDetail(
                file_id=documents[0].file_id,
                name=documents[0].name,
                mime_type=documents[0].mime_type,
                modified_at=documents[0].modified_at,
                text="",
                passages=(),
            )
        )
    return [
        {
            "file_id": item.file_id,
            "name": item.name,
            "mime_type": item.mime_type,
            "modified_at": item.modified_at,
        }
        for item in documents
    ]
