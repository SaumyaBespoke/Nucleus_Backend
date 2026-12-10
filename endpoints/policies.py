"""Company policy document: read for everyone; manage for Super Admin and HR Admin.

GET  /policies/current                      current policy (text + metadata)
GET  /policies/current/file?download=1      the current file
GET  /policies/versions                     version history            (manager)
GET  /policies/versions/{id}                one version with its text  (manager)
GET  /policies/versions/{id}/file           that version's file        (manager)
GET  /policies/storage-providers            where uploads can be kept  (manager)
POST /policies/upload                       replace with a PDF/Word    (manager)
PUT  /policies/text                         save edited text           (manager)
POST /policies/versions/{id}/restore        restore an earlier version (manager)
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

import security
from database import get_db
from services import policy_library as library

router = APIRouter()


class PolicyTextBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=library.MAX_TEXT_CHARS)
    note: str | None = Field(default=None, max_length=500)


class RestoreBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500)


def file_response(version, *, download: bool) -> Response:
    name = library.download_name(version)
    disposition = "attachment" if download else "inline"
    media = "text/markdown; charset=utf-8" if version.mime_type == library.MARKDOWN else version.mime_type
    return Response(
        content=library.version_content(version),
        media_type=media,
        headers={
            # Plain ASCII name for `filename` (a percent-encoded one was saved as "HR20Policy.pdf"),
            # the exact name for `filename*`.
            "Content-Disposition": (
                f"{disposition}; filename=\"{name.encode('ascii', 'ignore').decode('ascii').replace(chr(34), '') or 'policy'}\"; "
                f"filename*=UTF-8''{quote(name)}"
            ),
            "Cache-Control": "no-store, private, max-age=0",
        },
    )


def _commit(db, action):
    try:
        result = action()
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@router.get("/policies/current")
def current_policy(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    viewer = library.require_reader(current_user, db)
    return library.current_policy(db, viewer)


@router.get("/policies/current/file")
def current_policy_file(
    download: bool = Query(default=False),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    library.require_reader(current_user, db)
    version = library.current_version(db)
    if version is None:
        raise HTTPException(status_code=404, detail="No policy file has been published in Nucleus yet")
    return file_response(version, download=download)


@router.get("/policies/versions")
def policy_versions(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    library.require_manager(current_user, db)
    return {"versions": library.list_versions(db)}


@router.get("/policies/versions/{version_id}")
def policy_version(version_id: str, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    library.require_manager(current_user, db)
    return library.version_view(db, library.get_version(db, version_id), with_text=True)


@router.get("/policies/versions/{version_id}/file")
def policy_version_file(
    version_id: str,
    download: bool = Query(default=False),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    library.require_manager(current_user, db)
    return file_response(library.get_version(db, version_id), download=download)


@router.get("/policies/storage-providers")
def policy_storage_providers(current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    """Configured storage providers for policy uploads (no settings or credentials are returned)."""
    library.require_manager(current_user, db)
    return library.storage_options()


@router.post("/policies/upload", status_code=201)
def upload_policy(
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    note: str | None = Form(default=None),
    storage_provider: str | None = Form(default=None),
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    actor = library.require_manager(current_user, db)
    # A plain def (M-01): the upload, extraction and database writes run in a worker thread.
    content = file.file.read(library.MAX_POLICY_FILE_BYTES + 1)
    try:
        # Commits itself, so a failed commit can also remove the file it stored.
        version = library.upload_policy_and_commit(
            db, actor=actor, file_name=file.filename or "policy", mime_type=file.content_type or "",
            content=content, title=title, note=note, storage_provider=storage_provider,
        )
    except Exception:
        db.rollback()
        raise
    return library.version_view(db, version)


@router.put("/policies/text")
def edit_policy_text(body: PolicyTextBody, current_user: dict = Depends(security.get_current_user), db: Session = Depends(get_db)):
    actor = library.require_manager(current_user, db)
    version = _commit(db, lambda: library.edit_policy_text(db, actor=actor, title=body.title, text=body.text, note=body.note))
    return library.version_view(db, version)


@router.post("/policies/versions/{version_id}/restore")
def restore_policy_version(
    version_id: str,
    body: RestoreBody | None = None,
    current_user: dict = Depends(security.get_current_user),
    db: Session = Depends(get_db),
):
    actor = library.require_manager(current_user, db)
    version = _commit(db, lambda: library.restore_version(db, actor=actor, version_id=version_id, note=body.note if body else None))
    return library.version_view(db, version)
