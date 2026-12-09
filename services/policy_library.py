"""The company policy document, managed and versioned inside Nucleus.

Who may do what (enforced here):

* every active signed-in user may read the current policy and its file;
* an active Super Admin or HR Admin may upload a replacement file, edit the
  text, list and read every version, and restore an earlier version.

Every change creates a new version; nothing is overwritten. The current
version is copied into ``nc_leave_policy_document`` (the record the
assistant's policy tools read), so new wording is used immediately.

Where an uploaded file is kept is chosen per upload (Google Drive or AWS S3,
through ``services.document_storage``). Whatever the provider, the same steps
run: store the file, read it back from the provider, extract and split it with
the same extractor, and publish it as a new version. This module contains no
provider-specific code.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func

import security
from models.leave_policy_document import nc_leave_policy_document
from models.policy_version import nc_policy_version
from models.user import nc_user
from services import document_storage as storage
from services.leave.policy_document_service import (
    MAX_POLICY_FILE_BYTES,
    extract_passages_result,
)

logger = logging.getLogger(__name__)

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
        "storage_provider": version.storage_provider,
        "storage_label": storage.PROVIDER_LABELS.get(version.storage_provider, version.storage_provider),
        "file_size": version.file_size,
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


def version_content(version) -> bytes:
    """The version's file bytes, read from the provider recorded on the version."""
    if version.storage_provider == storage.PROVIDER_DATABASE:
        return version.content
    try:
        return storage.get_document_storage(version.storage_provider, for_upload=False).download(
            version.storage_object_id
        )
    except storage.DocumentNotFound as exc:
        raise HTTPException(status_code=404, detail="The policy file is no longer in storage") from exc
    except storage.DocumentStorageError as exc:
        raise HTTPException(status_code=503, detail="The policy file storage is temporarily unavailable") from exc


def storage_options() -> dict:
    """Where an HR Admin may upload a policy file right now (default first)."""
    providers = storage.configured_providers()
    return {
        "default": storage.default_provider(),
        "providers": [{"id": p, "label": storage.PROVIDER_LABELS[p]} for p in providers],
    }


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
             uncertain=False, restored_from=None, stored=None, file_size=None, file_checksum=None) -> nc_policy_version:
    """Add a version and make it current. ``stored`` (a StoredDocument, or None for
    bytes kept in ``content``) records where the file lives."""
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
        content=content if stored is None else None,
        storage_provider=stored.provider if stored is not None else storage.PROVIDER_DATABASE,
        storage_object_id=stored.object_id if stored is not None else None,
        file_size=file_size,
        file_checksum_sha256=file_checksum,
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


def _resolve_upload_provider(requested: str | None) -> str:
    """The provider this upload goes to: the HR Admin's choice, else the default."""
    if requested in (None, ""):
        return storage.default_provider()
    if requested not in storage.CLOUD_PROVIDERS:
        raise HTTPException(status_code=422, detail="Choose Google Drive or AWS S3")
    if requested not in storage.configured_providers():
        raise HTTPException(
            status_code=422,
            detail=f"{storage.PROVIDER_LABELS[requested]} is not configured for policy uploads",
        )
    return requested


def _extract(content: bytes, mime_type: str):
    """The one extraction/splitting step every upload goes through."""
    try:
        return extract_passages_result(content, mime_type)
    except Exception as exc:
        raise HTTPException(status_code=422, detail="The file could not be read") from exc


def upload_policy(db, *, actor, file_name: str, mime_type: str, content: bytes, title: str | None,
                  note: str | None, storage_provider: str | None = None):
    """Replace the policy with an uploaded PDF or Word file.

    The same pipeline runs for every provider:
    validate -> store with the provider -> read the stored file back ->
    extract and split into passages -> publish a new version (which also
    updates the record the assistant reads).
    If any step after storing fails, the stored object is removed again and no
    version is created.
    """
    if mime_type not in UPLOAD_TYPES:
        lowered = (file_name or "").lower()
        mime_type = PDF if lowered.endswith(".pdf") else DOCX if lowered.endswith(".docx") else mime_type
    if mime_type not in UPLOAD_TYPES:
        raise HTTPException(status_code=422, detail="Upload a PDF or Word (.docx) file")
    if not content:
        raise HTTPException(status_code=422, detail="The file is empty")
    if len(content) > MAX_POLICY_FILE_BYTES:
        raise HTTPException(status_code=422, detail="The file is larger than 15 MB")
    provider = _resolve_upload_provider(storage_provider)
    file_name = file_name or f"policy{UPLOAD_TYPES[mime_type]}"
    checksum = storage.sha256_hex(content)

    stored = None
    adapter = None
    if provider != storage.PROVIDER_DATABASE:
        adapter = storage.get_document_storage(provider)
        try:
            stored = adapter.upload(file_name=file_name, mime_type=mime_type, content=content)
        except storage.DocumentStorageError as exc:
            raise HTTPException(
                status_code=502, detail=f"The file could not be stored in {storage.PROVIDER_LABELS[provider]}"
            ) from exc

    try:
        if adapter is not None:
            try:
                processed = adapter.read_content(stored.object_id)
            except storage.DocumentStorageError as exc:
                raise HTTPException(status_code=502, detail="The stored file could not be read back") from exc
            if storage.sha256_hex(processed) != checksum:
                raise HTTPException(status_code=502, detail="The stored file does not match the upload")
        else:
            processed = content
        extraction = _extract(processed, mime_type)
        passages = [{"text": p.text, "page": p.page, "section": p.section} for p in extraction.passages]
        text = "\n".join(p["text"] for p in passages).strip()
        return _publish(
            db, actor=actor, title=title or re.sub(r"\.(pdf|docx)$", "", file_name, flags=re.I),
            note=note, source="upload", file_name=file_name,
            mime_type=mime_type, content=processed, text=text, passages=passages,
            uncertain=extraction.structure_uncertain, stored=stored,
            file_size=len(processed), file_checksum=checksum,
        )
    except Exception:
        if stored is not None:
            discard_stored(adapter, stored)
        raise


def discard_stored(adapter, stored) -> None:
    """Undo an upload whose processing failed (best effort; Drive: to trash)."""
    try:
        adapter.delete(stored.object_id)
    except storage.DocumentStorageError:
        logger.warning("Could not remove uploaded policy file %s/%s; remove it manually", stored.provider, stored.object_id)


def upload_policy_and_commit(db, **kwargs):
    """``upload_policy``, then commit.

    If the final commit fails, the transaction is rolled back and the file
    stored for this upload is removed again, so no file is left without a
    version. Every upload writes a new object, and the removal is skipped
    whenever a committed version still references that object, so an existing
    document or another version is never removed.
    """
    version = upload_policy(db, **kwargs)
    stored = _stored_ref(version)  # read before commit/rollback expires the row
    try:
        db.commit()
    except Exception:
        db.rollback()
        if stored is not None:
            discard_uncommitted_upload(db, stored)
        raise
    return version


def discard_uncommitted_upload(db, stored) -> None:
    """Remove ``stored`` unless a committed version references it.

    When the database cannot confirm that (for example it is down), the file is
    kept and logged rather than risk removing a file a version may use.
    """
    try:
        referenced = (
            db.query(nc_policy_version.version_id)
            .filter(
                nc_policy_version.storage_provider == stored.provider,
                nc_policy_version.storage_object_id == stored.object_id,
            )
            .first()
            is not None
        )
    except Exception:
        db.rollback()
        logger.warning("Kept uploaded policy file %s/%s: could not confirm it is unused", stored.provider, stored.object_id)
        return
    if referenced:
        return
    try:
        adapter = storage.get_document_storage(stored.provider, for_upload=False)
    except storage.DocumentStorageError:
        logger.warning("Could not remove uploaded policy file %s/%s; remove it manually", stored.provider, stored.object_id)
        return
    discard_stored(adapter, stored)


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
        restored_from=old.version_id, stored=_stored_ref(old),
        file_size=old.file_size, file_checksum=old.file_checksum_sha256,
    )


def _stored_ref(version):
    """The same stored file as ``version`` (a restore never copies the file)."""
    if version.storage_provider == storage.PROVIDER_DATABASE:
        return None
    return storage.StoredDocument(
        provider=version.storage_provider, object_id=version.storage_object_id,
        file_name=version.file_name, mime_type=version.mime_type,
    )
