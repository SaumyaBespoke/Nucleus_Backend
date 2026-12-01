"""The company policy document, managed and versioned inside Nucleus.

Who may do what (enforced here):

* every active signed-in user may read the current policy and its file;
* an active Super Admin or HR Admin may upload a replacement file, edit the
  text, list and read every version, and restore an earlier version.

Every change creates a new version; nothing is overwritten. The current
version is copied into ``nc_leave_policy_document`` (the record the
assistant's policy tools read), so new wording is used immediately.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func

import security
from models.leave_policy_document import nc_leave_policy_document
from models.policy_version import nc_policy_version
from models.user import nc_user
from services.leave.policy_document_service import (
    MAX_POLICY_FILE_BYTES,
    PolicyDocumentError,
    extract_passages_result,
)

MANAGER_LEVELS = (security.ORGANIZATION_ADMIN, security.HR_ADMIN)
FILE_ID_PREFIX = "nucleus-"
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MARKDOWN = "text/markdown"
UPLOAD_TYPES = {PDF: ".pdf", DOCX: ".docx"}
MAX_TEXT_CHARS = 400_000


# --- permissions -------------------------------------------------------------


def require_reader(current_user: dict, db):
    user = security.get_request_user(current_user, db)
    if not security.account_is_active(user):
        raise HTTPException(status_code=403, detail="Access denied")
    return user


def can_manage(user) -> bool:
    return user.accessLevel in MANAGER_LEVELS and security.account_is_active(user)


def require_manager(current_user: dict, db):
    user = security.require_roles(current_user, db, MANAGER_LEVELS)
    if not security.account_is_active(user):
        raise HTTPException(status_code=403, detail="Access denied")
    return user


# --- reading -----------------------------------------------------------------


def current_version(db):
    """The Nucleus version in effect, or None.

    None also when an HR Admin's later Google Drive sync replaced it: the
    record the assistant reads is the single source of truth for "current".
    """
    version = db.query(nc_policy_version).filter(nc_policy_version.is_current.is_(True)).one_or_none()
    if version is None:
        return None
    record = db.query(nc_leave_policy_document).filter(nc_leave_policy_document.singleton_key == 1).one_or_none()
    if record is not None and record.drive_file_id != f"{FILE_ID_PREFIX}{version.version_id}":
        return None
    return version


def _name(db, user_id) -> str | None:
    if user_id is None:
        return None
    user = db.get(nc_user, user_id)
    if user is None:
        return None
    return " ".join(p for p in (user.firstName, user.lastName) if p and p != "None") or user.emailID


def version_view(db, version, *, with_text: bool = False) -> dict:
    view = {
        "version_id": str(version.version_id),
        "version_number": version.version_number,
        "title": version.title,
        "note": version.note,
        "source": version.source,
        "file_name": version.file_name,
        "mime_type": version.mime_type,
        "is_current": version.is_current,
        "created_at": version.created_at,
        "created_by": _name(db, version.created_by),
        "file_id": f"{FILE_ID_PREFIX}{version.version_id}",
    }
    if with_text:
        view["text"] = version.extracted_text
    return view


def current_policy(db, viewer) -> dict:
    """The current policy for the HR Policies page.

    Before anything is published in Nucleus, the copy synced from Google
    Drive (if any) is shown read-only, and is the starting text for edits.
    """
    version = current_version(db)
    manage = can_manage(viewer)
    if version is not None:
        return {"origin": "nucleus", "can_manage": manage, **version_view(db, version, with_text=True), "has_file": True}
    synced = db.query(nc_leave_policy_document).filter(nc_leave_policy_document.singleton_key == 1).one_or_none()
    if synced is not None:
        return {
            "origin": "drive_sync",
            "can_manage": manage,
            "version_id": None,
            "version_number": 0,
            "title": synced.document_name,
            "note": "Synchronised from Google Drive",
            "source": "drive_sync",
            "file_name": synced.document_name,
            "mime_type": synced.mime_type,
            "is_current": True,
            "created_at": synced.synced_at,
            "created_by": _name(db, synced.synced_by),
            "file_id": synced.drive_file_id,
            "text": synced.extracted_text,
            "has_file": False,
        }
    return {"origin": "none", "can_manage": manage, "version_number": 0, "text": "", "has_file": False}


def list_versions(db) -> list[dict]:
    rows = db.query(nc_policy_version).order_by(nc_policy_version.version_number.desc()).all()
    return [version_view(db, row) for row in rows]


def get_version(db, version_id) -> nc_policy_version:
    version = db.get(nc_policy_version, _uuid(version_id))
    if version is None:
        raise HTTPException(status_code=404, detail="policy version does not exist")
    return version


def version_for_file_id(db, file_id: str):
    """The version behind a ``nucleus-<id>`` file id, or None for other ids."""
    if not str(file_id).startswith(FILE_ID_PREFIX):
        return None
    try:
        return db.get(nc_policy_version, uuid.UUID(str(file_id)[len(FILE_ID_PREFIX):]))
    except ValueError:
        return None


def download_name(version) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]", "", version.title).strip() or "policy"
    if version.mime_type == MARKDOWN:
        return f"{base}.md"
    ext = UPLOAD_TYPES.get(version.mime_type, "")
    return base if base.lower().endswith(ext) else f"{base}{ext}"


# --- changing ----------------------------------------------------------------


def _uuid(value) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="policy version does not exist") from exc


def _hash(text: str, passages: list[dict], uncertain: bool) -> str:
    canonical = json.dumps(
        {"text": text, "passages": passages, "structure_uncertain": uncertain},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_MARKDOWN_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*\S)\s*$")
# Numbered headings such as "5. Attendance and work from home" or "5.3 Late arrival: ...".
_NUMBERED_HEADING = re.compile(r"^\s*(\d+(?:\.\d+)*)\.?\s+(\S.*)$")
MAX_PASSAGE_CHARS = 1200


def text_passages(text: str) -> list[dict]:
    """Split edited text into small sections the assistant can search.

    A new section starts at every Markdown heading or numbered heading; any
    section longer than MAX_PASSAGE_CHARS is split further at line breaks.
    """
    passages: list[dict] = []
    section: str | None = None
    lines: list[str] = []

    def pieces(line: str):
        """Long lines are cut at spaces so no passage exceeds the limit."""
        while len(line) > MAX_PASSAGE_CHARS:
            cut = line.rfind(" ", 0, MAX_PASSAGE_CHARS) or MAX_PASSAGE_CHARS
            yield line[:cut]
            line = line[cut:].lstrip()
        yield line

    def flush():
        chunk: list[str] = []
        for line in (piece for raw in lines for piece in pieces(raw)):
            if chunk and len("\n".join(chunk + [line])) > MAX_PASSAGE_CHARS:
                passages.append({"text": "\n".join(chunk).strip(), "page": None, "section": section})
                chunk = []
            chunk.append(line)
        if "".join(chunk).strip():
            passages.append({"text": "\n".join(chunk).strip(), "page": None, "section": section})

    for line in text.splitlines():
        markdown = _MARKDOWN_HEADING.match(line)
        numbered = _NUMBERED_HEADING.match(line)
        if markdown or numbered:
            flush()
            title = markdown.group(1) if markdown else f"{numbered.group(1)} {numbered.group(2)}"
            section, lines = title.split(":")[0][:120], [line]
        else:
            lines.append(line)
    flush()
    return [p for p in passages if p["text"]]


def _publish(db, *, actor, title, note, source, file_name, mime_type, content, text, passages,
             uncertain=False, restored_from=None) -> nc_policy_version:
    if not text.strip():
        raise HTTPException(status_code=422, detail="The policy has no readable text")
    now = datetime.now(timezone.utc)
    number = (db.query(func.max(nc_policy_version.version_number)).scalar() or 0) + 1
    content_hash = _hash(text, passages, uncertain)
    db.query(nc_policy_version).filter(nc_policy_version.is_current.is_(True)).update(
        {nc_policy_version.is_current: False}, synchronize_session=False
    )
    db.flush()
    version = nc_policy_version(
        version_id=uuid.uuid4(),
        version_number=number,
        title=title.strip()[:200],
        note=(note or "").strip()[:500] or None,
        source=source,
        restored_from=restored_from,
        file_name=file_name[:255],
        mime_type=mime_type,
        content=content,
        content_hash=content_hash,
        extracted_text=text,
        passages=passages,
        structure_uncertain=uncertain,
        is_current=True,
        created_by=actor.user_id,
        created_at=now,
    )
    db.add(version)
    db.flush()

    # The record the assistant reads.
    record = (
        db.query(nc_leave_policy_document)
        .filter(nc_leave_policy_document.singleton_key == 1)
        .with_for_update()
        .one_or_none()
    )
    if record is None:
        record = nc_leave_policy_document(singleton_key=1, created_at=now)
        db.add(record)
    record.drive_file_id = f"{FILE_ID_PREFIX}{version.version_id}"
    record.document_name = version.title
    record.mime_type = mime_type
    record.content_hash = content_hash
    record.drive_modified_at = now
    record.extracted_text = text
    record.passages = passages
    record.structure_uncertain = uncertain
    record.synced_at = now
    record.synced_by = actor.user_id
    record.updated_at = now
    db.flush()
    return version


def upload_policy(db, *, actor, file_name: str, mime_type: str, content: bytes, title: str | None, note: str | None):
    """Replace the policy with an uploaded PDF or Word file."""
    if mime_type not in UPLOAD_TYPES:
        lowered = (file_name or "").lower()
        mime_type = PDF if lowered.endswith(".pdf") else DOCX if lowered.endswith(".docx") else mime_type
    if mime_type not in UPLOAD_TYPES:
        raise HTTPException(status_code=422, detail="Upload a PDF or Word (.docx) file")
    if not content:
        raise HTTPException(status_code=422, detail="The file is empty")
    if len(content) > MAX_POLICY_FILE_BYTES:
        raise HTTPException(status_code=422, detail="The file is larger than 15 MB")
    try:
        extraction = extract_passages_result(content, mime_type)
    except PolicyDocumentError as exc:
        raise HTTPException(status_code=422, detail="The file could not be read") from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail="The file could not be read") from exc
    passages = [{"text": p.text, "page": p.page, "section": p.section} for p in extraction.passages]
    text = "\n".join(p["text"] for p in passages).strip()
    return _publish(
        db, actor=actor, title=title or re.sub(r"\.(pdf|docx)$", "", file_name or "Policy", flags=re.I),
        note=note, source="upload", file_name=file_name or f"policy{UPLOAD_TYPES[mime_type]}",
        mime_type=mime_type, content=content, text=text, passages=passages,
        uncertain=extraction.structure_uncertain,
    )


def edit_policy_text(db, *, actor, title: str, text: str, note: str | None):
    """Save edited policy text (Markdown) as a new version."""
    text = (text or "").replace("\r\n", "\n").strip()
    if len(text) > MAX_TEXT_CHARS:
        raise HTTPException(status_code=422, detail="The policy text is too long")
    title = (title or "").strip() or "Company policy"
    return _publish(
        db, actor=actor, title=title, note=note, source="edit",
        file_name=f"{re.sub(r'[^A-Za-z0-9._ -]', '', title) or 'policy'}.md",
        mime_type=MARKDOWN, content=text.encode("utf-8"), text=text, passages=text_passages(text),
    )


def restore_version(db, *, actor, version_id, note: str | None):
    """Make an earlier version current again, as a new version."""
    old = get_version(db, version_id)
    if old.is_current:
        raise HTTPException(status_code=409, detail="This version is already the current policy")
    return _publish(
        db, actor=actor, title=old.title, note=note or f"Restored version {old.version_number}",
        source="restore", file_name=old.file_name, mime_type=old.mime_type, content=old.content,
        text=old.extracted_text, passages=old.passages, uncertain=old.structure_uncertain,
        restored_from=old.version_id,
    )
