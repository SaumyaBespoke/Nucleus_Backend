"""Stream the configured private payslip PDF from Google Drive.

Callers must already have authorized the signed-in user. This module does not
talk to the chat model and does not create share links or signed URLs.
"""

import logging
import os
import re
from collections.abc import Iterator
from typing import NoReturn

import requests
from fastapi import HTTPException
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

logger = logging.getLogger("nucleus.payslip_ai")

_DRIVE_READONLY = ("https://www.googleapis.com/auth/drive.readonly",)
_FILE_ID = re.compile(r"^[A-Za-z0-9_-]{8,200}$")
_PDF_PREFIX = b"%PDF-"
_UNAVAILABLE = "Payslip file is unavailable"


def attachment_filename(drive_name: str | None) -> str:
    """Return a safe PDF attachment name from Drive metadata."""
    base = str(drive_name or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "", base).strip(" .")
    if not cleaned or cleaned in {".", ".."} or not cleaned.lower().endswith(".pdf"):
        return "payslip.pdf"
    if len(cleaned) > 120:
        cleaned = cleaned[:116].rstrip(" .") + ".pdf"
    return cleaned


def _require_file_id() -> str:
    file_id = os.getenv("PAYSLIP_GOOGLE_DRIVE_FILE_ID", "").strip()
    if not _FILE_ID.fullmatch(file_id):
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)
    return file_id


def _drive_session() -> AuthorizedSession:
    path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)
    try:
        credentials = service_account.Credentials.from_service_account_file(
            path,
            scopes=_DRIVE_READONLY,
        )
        return AuthorizedSession(credentials)
    except Exception:
        logger.error("Payslip Drive credentials could not be loaded")
        raise HTTPException(status_code=503, detail=_UNAVAILABLE)


def _raise_unavailable() -> NoReturn:
    raise HTTPException(status_code=404, detail=_UNAVAILABLE)


def _pdf_name(session: AuthorizedSession, file_id: str) -> str:
    try:
        metadata = session.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "name,mimeType", "supportsAllDrives": "true"},
            timeout=30,
        )
    except requests.RequestException:
        logger.error("Payslip Drive metadata request failed")
        _raise_unavailable()
    try:
        if metadata.status_code != 200:
            _raise_unavailable()
        try:
            payload = metadata.json()
        except ValueError:
            _raise_unavailable()
        if not isinstance(payload, dict) or payload.get("mimeType") != "application/pdf":
            _raise_unavailable()
        name = payload.get("name")
        return attachment_filename(name if isinstance(name, str) else None)
    finally:
        metadata.close()


def _media_response(session: AuthorizedSession, file_id: str):
    try:
        return session.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"alt": "media", "supportsAllDrives": "true"},
            stream=True,
            timeout=60,
        )
    except requests.RequestException:
        logger.error("Payslip Drive media request failed")
        _raise_unavailable()


def validated_pdf_chunks(media) -> Iterator[bytes]:
    """Yield the Drive body after confirming it starts with a PDF header.

    The iterator is not started until the header has been checked, so a
    non-PDF response can be rejected before any bytes are returned.
    """
    if getattr(media, "status_code", None) != 200:
        _raise_unavailable()
    iterator = media.iter_content(chunk_size=64 * 1024)
    buffered = bytearray()
    queued: list[bytes] = []
    try:
        for chunk in iterator:
            if not chunk:
                continue
            queued.append(chunk)
            buffered.extend(chunk)
            if len(buffered) >= len(_PDF_PREFIX):
                break
    except Exception:
        logger.error("Payslip Drive media read failed")
        _raise_unavailable()
    if not bytes(buffered).startswith(_PDF_PREFIX):
        _raise_unavailable()

    def remaining() -> Iterator[bytes]:
        yield from queued
        for chunk in iterator:
            if chunk:
                yield chunk

    return remaining()


def stream_configured_payslip() -> tuple[str, Iterator[bytes]]:
    """Open the configured PDF and return its attachment name plus a byte stream."""
    file_id = _require_file_id()
    session = _drive_session()
    media = None
    try:
        filename = _pdf_name(session, file_id)
        media = _media_response(session, file_id)
        chunks = validated_pdf_chunks(media)
    except HTTPException:
        if media is not None:
            media.close()
        session.close()
        raise
    except Exception:
        if media is not None:
            media.close()
        session.close()
        logger.error("Payslip Drive download failed")
        _raise_unavailable()

    def body() -> Iterator[bytes]:
        try:
            yield from chunks
        finally:
            media.close()
            session.close()

    return filename, body()
