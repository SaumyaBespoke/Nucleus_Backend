"""Local file storage for uploads (Phase 4.2: persistent, configurable root).

FILE_STORAGE_ROOT is the directory every uploaded file is written to. Unset, it is
``<repository>/uploads`` exactly as before; a relative value is resolved against the
repository, never the process's current directory. Production points it at a
persistent, backed-up volume (for example ``/var/lib/nucleus/files``).

Layout under the root:

    employees/<employee_code>/photo/<uuid>.<ext>       profile photographs
    employees/<employee_code>/documents/<uuid>.<ext>   employee documents
    JD/<job_id>.pdf                                    job descriptions
    resumes/<ref_id>.pdf                               referral resumes

Stored references do not change: employee files are still recorded as
``uploads/employees/<code>/...`` and job descriptions as ``./JD/<job_id>.pdf``. The
``uploads/`` prefix names the storage root, whichever directory that is, so the same
database rows work locally and on a server. Files written before a root was
configured stay readable from their old place under the repository.
"""

import os
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STORAGE_ROOT = PROJECT_ROOT / "uploads"
REFERENCE_PREFIX = "uploads/"  # stored references start with this; it stands for the storage root
EMPLOYEES_FOLDER = "employees"
JOB_DESCRIPTIONS_FOLDER = "JD"
RESUMES_FOLDER = "resumes"
RECRUITMENT_FOLDERS = (JOB_DESCRIPTIONS_FOLDER, RESUMES_FOLDER)

PHOTO_MAX_BYTES = 5 * 1024 * 1024
DOCUMENT_MAX_BYTES = 10 * 1024 * 1024

CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "pdf": "application/pdf",
}


def storage_root() -> Path:
    """The configured storage directory (FILE_STORAGE_ROOT), read on every call."""
    configured = os.getenv("FILE_STORAGE_ROOT", "").strip()
    if not configured:
        return DEFAULT_STORAGE_ROOT
    path = Path(configured).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def ensure_storage_dirs() -> Path:
    """Create the root and its top-level folders; fails loudly if the root is not writable."""
    root = storage_root()
    for folder in (EMPLOYEES_FOLDER, *RECRUITMENT_FOLDERS):
        (root / folder).mkdir(parents=True, exist_ok=True)
    return root


def detect_kind(data: bytes, allowed: set[str]) -> str:
    if data.startswith(b"\xff\xd8\xff") and "jpg" in allowed:
        return "jpg"
    if data.startswith(b"\x89PNG") and "png" in allowed:
        return "png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP" and "webp" in allowed:
        return "webp"
    if data.startswith(b"%PDF") and "pdf" in allowed:
        return "pdf"
    raise HTTPException(status_code=400, detail="Unsupported file type")


def read_upload(file: UploadFile, max_bytes: int, allowed: set[str]) -> tuple[bytes, str, str]:
    data = file.file.read(max_bytes + 1)
    if not data:
        raise HTTPException(status_code=400, detail="File is empty")
    if len(data) > max_bytes:
        raise HTTPException(status_code=400, detail="File exceeds the size limit")
    kind = detect_kind(data, allowed)
    return data, kind, CONTENT_TYPES[kind]


# --- employee photos and documents ---------------------------------------------------


def employee_dir(employee_code: int) -> Path:
    return storage_root() / EMPLOYEES_FOLDER / str(employee_code)


def _legacy_employee_dir(employee_code: int) -> Path:
    return DEFAULT_STORAGE_ROOT / EMPLOYEES_FOLDER / str(employee_code)


def save_bytes(employee_code: int, folder: str, kind: str, data: bytes) -> str:
    target_dir = employee_dir(employee_code) / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4()}.{kind}"
    (target_dir / filename).write_bytes(data)
    return f"{REFERENCE_PREFIX}{EMPLOYEES_FOLDER}/{employee_code}/{folder}/{filename}"


def _candidates(employee_code: int, reference: str) -> list[tuple[Path, Path]]:
    """(file, directory it must stay inside) for each place a stored reference may live."""
    reference = reference.replace("\\", "/")
    places = []
    if reference.startswith(REFERENCE_PREFIX):
        places.append((storage_root() / reference[len(REFERENCE_PREFIX):], employee_dir(employee_code)))
    # Where files were written before FILE_STORAGE_ROOT existed (identical when it is unset).
    places.append((PROJECT_ROOT / reference, _legacy_employee_dir(employee_code)))
    return places


def _inside(target: Path, root: Path) -> bool:
    return target == root or root in target.parents


def _locate(employee_code: int, reference: str) -> tuple[Path | None, bool]:
    """The existing file for a reference, and whether any candidate passed the path check."""
    allowed = False
    for candidate, root in _candidates(employee_code, reference):
        target, root = candidate.resolve(), root.resolve()
        if not _inside(target, root):
            continue
        allowed = True
        if target.is_file():
            return target, True
    return None, allowed


def resolve_stored_file(employee_code: int, relative_path: str) -> Path:
    target, allowed = _locate(employee_code, relative_path)
    if not allowed:
        raise HTTPException(status_code=403, detail="Access denied")
    if target is None:
        raise HTTPException(status_code=404, detail="File not found")
    return target


def remove_stored_file(employee_code: int, relative_path: str | None) -> None:
    if not relative_path:
        return
    target, _allowed = _locate(employee_code, relative_path)
    if target is not None:
        target.unlink()


# --- job descriptions and resumes ------------------------------------------------------


def save_recruitment_pdf(folder: str, file_id: str, data: bytes) -> Path:
    """Write a validated PDF as <root>/<folder>/<file_id>.pdf (file_id must be a UUID)."""
    if folder not in RECRUITMENT_FOLDERS:
        raise ValueError(f"Unknown recruitment folder: {folder}")
    name = f"{UUID(str(file_id))}.pdf"
    target_dir = storage_root() / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / name
    path.write_bytes(data)
    return path


def discard_file(path: Path | None) -> None:
    """Remove a file written for a request that then failed (best effort)."""
    if path is not None:
        path.unlink(missing_ok=True)
