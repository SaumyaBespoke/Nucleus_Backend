from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
UPLOAD_ROOT = PROJECT_ROOT / "uploads" / "employees"
PHOTO_MAX_BYTES = 5 * 1024 * 1024
DOCUMENT_MAX_BYTES = 10 * 1024 * 1024

CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "pdf": "application/pdf",
}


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


def employee_dir(employee_code: int) -> Path:
    return UPLOAD_ROOT / str(employee_code)


def save_bytes(employee_code: int, folder: str, kind: str, data: bytes) -> str:
    target_dir = employee_dir(employee_code) / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4()}.{kind}"
    path = target_dir / filename
    path.write_bytes(data)
    return path.relative_to(PROJECT_ROOT).as_posix()


def resolve_stored_file(employee_code: int, relative_path: str) -> Path:
    root = employee_dir(employee_code).resolve()
    target = (PROJECT_ROOT / relative_path).resolve()
    if root != target and root not in target.parents:
        raise HTTPException(status_code=403, detail="Access denied")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return target


def remove_stored_file(employee_code: int, relative_path: str | None) -> None:
    if not relative_path:
        return
    root = employee_dir(employee_code).resolve()
    target = (PROJECT_ROOT / relative_path).resolve()
    if root == target or root in target.parents:
        if target.is_file():
            target.unlink()
