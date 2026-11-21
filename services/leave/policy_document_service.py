"""Read HR policy documents from a configured Google Drive folder.

The folder explains policy. It is not the source of entitlements, accrual,
expiry, carry-forward, eligibility, or balances. Callers must not approve
leave or calculate a balance from the extracted text.

Credentials and the folder id come from the environment. This module does
not contain a service-account file or a folder id. When either setting is
missing, retrieval fails before a network call.

The caller owns the transaction. This module does not commit or roll back.
"""

import io
import os
import re
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree

from sqlalchemy.orm import Session

import security
from services.leave.identity import (
    AmbiguousEmployee,
    EmployeeNotFound,
    resolve_active_employee,
)

FOLDER_ENV = "GOOGLE_DRIVE_POLICY_FOLDER_ID"
CREDENTIALS_ENV = "GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE"
_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
_DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
_PDF_MIME = "application/pdf"
_GOOGLE_DOC_MIME = "application/vnd.google-apps.document"
_SUPPORTED_SOURCE_MIMES = frozenset({_PDF_MIME, _DOCX_MIME, _GOOGLE_DOC_MIME})
_DOWNLOAD_EXTENSIONS = {
    _PDF_MIME: ".pdf",
    _DOCX_MIME: ".docx",
}
_UNSAFE_FILENAME = re.compile(r'[\x00-\x1f\\/:*?"<>|]+')
# Technical resource limit for one policy payload. Not a page-count limit.
MAX_POLICY_FILE_BYTES = 15 * 1024 * 1024
_WORD_TEXT = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"


class PolicyDocumentError(Exception):
    """The document operation was refused."""

    status_code = 422


class PolicyDocumentForbidden(PolicyDocumentError):
    """The caller is neither an active employee nor an active HR reviewer."""

    status_code = 403


class PolicyDocumentNotFound(PolicyDocumentError):
    """The requested file is not in the configured folder."""

    status_code = 404


class PolicyDocumentUnavailable(PolicyDocumentError):
    """Drive is not configured or the Drive request failed."""

    status_code = 503


@dataclass(frozen=True)
class PolicyFile:
    """Metadata for one file in the policy folder."""

    file_id: str
    name: str
    mime_type: str
    modified_at: str | None
    trashed: bool = False


@dataclass(frozen=True)
class PolicyText:
    """Extracted text for one supported file."""

    file_id: str
    name: str
    mime_type: str
    modified_at: str | None
    text: str


@dataclass(frozen=True)
class PolicyPassage:
    """One page or section of extracted policy text."""

    text: str
    page: int | None = None
    section: str | None = None


@dataclass(frozen=True)
class PolicyDocumentDetail:
    """Extracted text plus page or section passages for one file."""

    file_id: str
    name: str
    mime_type: str
    modified_at: str | None
    text: str
    passages: tuple[PolicyPassage, ...]
    structure_uncertain: bool = False


@dataclass(frozen=True)
class PassageExtraction:
    """Passages plus whether layout/table structure is unreliable."""

    passages: list[PolicyPassage]
    structure_uncertain: bool = False


@dataclass(frozen=True)
class PolicyDocumentBytes:
    """Original file bytes for authenticated viewing or download."""

    file_id: str
    name: str
    mime_type: str
    modified_at: str | None
    content: bytes
    download_filename: str


POLICY_DOCUMENT_VIEW_PREFIX = "/api/1.0/leaves/policy-documents"


def _require_file_id(file_id: str) -> str:
    if not isinstance(file_id, str) or file_id.strip() == "":
        raise PolicyDocumentError("file_id is required")
    return file_id.strip()


def policy_document_text_path(file_id: str) -> str:
    """Return the authenticated Nucleus path for extracted policy text."""

    return f"{POLICY_DOCUMENT_VIEW_PREFIX}/{_require_file_id(file_id)}"


def policy_document_view_path(file_id: str) -> str:
    """Return the authenticated Nucleus path for viewing the original file."""

    return f"{POLICY_DOCUMENT_VIEW_PREFIX}/{_require_file_id(file_id)}/file"


def policy_document_download_path(file_id: str) -> str:
    """Return the authenticated Nucleus path for downloading the original file."""

    return f"{POLICY_DOCUMENT_VIEW_PREFIX}/{_require_file_id(file_id)}/download"


def safe_download_filename(name: str, mime_type: str) -> str:
    """Return a path-safe filename with an extension that matches the payload."""

    cleaned = _UNSAFE_FILENAME.sub("_", (name or "").strip()).strip(" .")
    cleaned = " ".join(cleaned.split())
    if cleaned == "":
        cleaned = "policy-document"
    cleaned = cleaned[:180]
    extension = _DOWNLOAD_EXTENSIONS.get(mime_type)
    if extension is None:
        return cleaned
    lower = cleaned.casefold()
    for known in _DOWNLOAD_EXTENSIONS.values():
        if lower.endswith(known) and known != extension:
            cleaned = cleaned[: -len(known)]
            lower = cleaned.casefold()
            break
    if not lower.endswith(extension):
        cleaned = f"{cleaned}{extension}"
    return cleaned


def list_policy_documents(session: Session, member_id, gateway=None) -> list[PolicyFile]:
    """List files currently in the configured folder.

    Trashed files are omitted. ``modified_at`` is the Drive timestamp and
    is the version the caller can compare on a later read.
    """

    _authorize(session, member_id)
    drive = gateway if gateway is not None else drive_from_environment()
    return _visible(drive.list_folder(drive.folder_id))


def read_policy_document(session: Session, member_id, file_id: str, gateway=None) -> PolicyText:
    """Download one file from the configured folder and extract its text."""

    detail = read_policy_document_detail(session, member_id, file_id, gateway=gateway)
    return PolicyText(
        file_id=detail.file_id,
        name=detail.name,
        mime_type=detail.mime_type,
        modified_at=detail.modified_at,
        text=detail.text,
    )


def download_policy_document(
    session: Session,
    member_id,
    file_id: str,
    gateway=None,
) -> PolicyDocumentBytes:
    """Return the original policy file bytes from the configured Drive folder.

    Only files currently in the folder are served. Google Docs are exported as
    DOCX, matching the existing extraction path. Credentials never leave this
    service.
    """

    listed, content, resolved_mime = _load_folder_file(
        session,
        member_id,
        file_id,
        gateway=gateway,
    )
    if listed.mime_type not in _SUPPORTED_SOURCE_MIMES:
        raise PolicyDocumentError("unsupported document format")
    if resolved_mime not in _DOWNLOAD_EXTENSIONS:
        raise PolicyDocumentError("unsupported document format")
    return PolicyDocumentBytes(
        file_id=listed.file_id,
        name=listed.name,
        mime_type=resolved_mime,
        modified_at=listed.modified_at,
        content=content,
        download_filename=safe_download_filename(listed.name, resolved_mime),
    )


def read_policy_document_detail(
    session: Session,
    member_id,
    file_id: str,
    gateway=None,
) -> PolicyDocumentDetail:
    """Download one file once and return text with page or section passages."""

    listed, content, resolved_mime = _load_folder_file(
        session,
        member_id,
        file_id,
        gateway=gateway,
    )
    extraction = extract_passages_result(content, resolved_mime)
    passages = tuple(extraction.passages)
    text = "\n".join(passage.text for passage in passages).strip()
    return PolicyDocumentDetail(
        file_id=listed.file_id,
        name=listed.name,
        mime_type=resolved_mime,
        modified_at=listed.modified_at,
        text=text,
        passages=passages,
        structure_uncertain=extraction.structure_uncertain,
    )


def _load_folder_file(session: Session, member_id, file_id: str, gateway=None):
    """Authorize, confirm folder membership, and download one file once."""

    _authorize(session, member_id)
    chosen = _require_file_id(file_id)
    drive = gateway if gateway is not None else drive_from_environment()
    current = {item.file_id: item for item in _visible(drive.list_folder(drive.folder_id))}
    listed = current.get(chosen)
    if listed is None:
        raise PolicyDocumentNotFound("policy document does not exist")
    content, mime_type = drive.download(chosen)
    if len(content) > MAX_POLICY_FILE_BYTES:
        raise PolicyDocumentError("policy document exceeds the allowed size")
    resolved_mime = mime_type or listed.mime_type
    return listed, content, resolved_mime


def extract_text(content: bytes, mime_type: str) -> str:
    """Return the text of a PDF or DOCX payload.

    A Google Doc is expected to have been exported as DOCX before this
    function is called.
    """

    return "\n".join(
        passage.text for passage in extract_passages_result(content, mime_type).passages
    ).strip()


def extract_passages(content: bytes, mime_type: str) -> list[PolicyPassage]:
    """Return page or section passages for a PDF or DOCX payload."""

    return extract_passages_result(content, mime_type).passages


def extract_passages_result(content: bytes, mime_type: str) -> PassageExtraction:
    """Return passages and whether table/layout structure is uncertain."""

    if mime_type == _PDF_MIME:
        return _pdf_extraction(content)
    if mime_type in {_DOCX_MIME, _GOOGLE_DOC_MIME}:
        return PassageExtraction(passages=_docx_passages(content), structure_uncertain=False)
    raise PolicyDocumentError("unsupported document format")


def drive_from_environment():
    """Build a read-only Drive client from the process environment."""

    folder_id = os.environ.get(FOLDER_ENV, "").strip()
    credentials_path = os.environ.get(CREDENTIALS_ENV, "").strip()
    if folder_id == "" or credentials_path == "":
        raise PolicyDocumentUnavailable(
            f"{FOLDER_ENV} and {CREDENTIALS_ENV} are required"
        )
    if not os.path.isfile(credentials_path):
        raise PolicyDocumentUnavailable(
            f"{CREDENTIALS_ENV} does not name a readable credentials file"
        )
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise PolicyDocumentUnavailable(
            "Google Drive client libraries are not installed"
        ) from exc
    credentials = service_account.Credentials.from_service_account_file(
        credentials_path,
        scopes=[_READONLY_SCOPE],
    )
    client = build("drive", "v3", credentials=credentials, cache_discovery=False)
    return GoogleDriveGateway(client, folder_id)


class GoogleDriveGateway:
    """List and download files through the Drive v3 client."""

    def __init__(self, client, folder_id: str):
        self._client = client
        self.folder_id = folder_id

    def list_folder(self, folder_id: str) -> list[PolicyFile]:
        files: list[PolicyFile] = []
        page_token = None
        query = f"'{folder_id}' in parents and trashed = false"
        try:
            while True:
                response = (
                    self._client.files()
                    .list(
                        q=query,
                        fields="nextPageToken, files(id, name, mimeType, modifiedTime, trashed)",
                        pageSize=100,
                        pageToken=page_token,
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                    .execute()
                )
                for item in response.get("files", []):
                    files.append(
                        PolicyFile(
                            file_id=item.get("id") or "",
                            name=item.get("name") or "",
                            mime_type=item.get("mimeType") or "",
                            modified_at=item.get("modifiedTime"),
                            trashed=item.get("trashed") is True,
                        )
                    )
                page_token = response.get("nextPageToken")
                if not page_token:
                    return files
        except Exception as exc:
            raise PolicyDocumentUnavailable("Google Drive request failed") from exc

    def download(self, file_id: str) -> tuple[bytes, str]:
        try:
            metadata = (
                self._client.files()
                .get(fileId=file_id, fields="mimeType, trashed", supportsAllDrives=True)
                .execute()
            )
        except Exception as exc:
            raise PolicyDocumentUnavailable("Google Drive request failed") from exc
        if metadata.get("trashed") is True:
            raise PolicyDocumentNotFound("policy document does not exist")
        mime_type = metadata.get("mimeType") or ""
        export = mime_type == _GOOGLE_DOC_MIME
        try:
            from googleapiclient.http import MediaIoBaseDownload

            request = (
                self._client.files().export_media(fileId=file_id, mimeType=_DOCX_MIME)
                if export
                else self._client.files().get_media(fileId=file_id)
            )
            buffer = io.BytesIO()
            downloader = MediaIoBaseDownload(buffer, request)
            finished = False
            while not finished:
                _, finished = downloader.next_chunk()
                if buffer.tell() > MAX_POLICY_FILE_BYTES:
                    raise PolicyDocumentError("policy document exceeds the allowed size")
        except PolicyDocumentError:
            raise
        except Exception as exc:
            raise PolicyDocumentUnavailable("Google Drive request failed") from exc
        if export:
            mime_type = _DOCX_MIME
        content = buffer.getvalue()
        if len(content) > MAX_POLICY_FILE_BYTES:
            raise PolicyDocumentError("policy document exceeds the allowed size")
        return content, mime_type


def _authorize(session: Session, member_id) -> None:
    """Allow an active employee or an HR Admin.

    A recruiter, organization admin, or unknown access level without an
    active employee row cannot read the policy folder.
    """

    try:
        resolve_active_employee(session, member_id)
    except EmployeeNotFound:
        if not security.is_hr_admin(session, member_id):
            raise PolicyDocumentForbidden(
                "an active employee or HR Admin is required"
            )
    except AmbiguousEmployee:
        raise


def _visible(items: list[PolicyFile]) -> list[PolicyFile]:
    return [item for item in items if item.file_id and item.trashed is False]


def _pdf_extraction(content: bytes) -> PassageExtraction:
    """Layout-aware PDF extraction with PyPDF2 fallback when tables fail."""

    try:
        return _pdf_extraction_pdfplumber(content)
    except PolicyDocumentError:
        raise
    except PolicyDocumentUnavailable:
        # Missing PDF libraries overall — surface as unavailable.
        raise
    except Exception:
        # Table/layout path failed: keep readable text via PyPDF2 and warn callers.
        return PassageExtraction(
            passages=_pdf_passages_pypdf2(content),
            structure_uncertain=True,
        )


def _pdf_extraction_pdfplumber(content: bytes) -> PassageExtraction:
    try:
        import pdfplumber
    except ImportError:
        # Prefer PyPDF2 fallback over hard failure when pdfplumber is absent.
        return PassageExtraction(
            passages=_pdf_passages_pypdf2(content),
            structure_uncertain=True,
        )
    passages: list[PolicyPassage] = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        if not pdf.pages:
            return PassageExtraction(passages=[], structure_uncertain=False)
        for index, page in enumerate(pdf.pages, start=1):
            tables = []
            try:
                tables = list(page.find_tables() or [])
            except Exception:
                tables = []
            body_page = page
            for table_index, table in enumerate(tables, start=1):
                try:
                    rows = table.extract()
                    markdown = _table_rows_to_markdown(rows)
                    if markdown:
                        passages.append(
                            PolicyPassage(
                                text=markdown,
                                page=index,
                                section=f"table-{table_index}",
                            )
                        )
                    bbox = getattr(table, "bbox", None)
                    if bbox is not None:
                        try:
                            body_page = body_page.outside_bbox(bbox)
                        except Exception:
                            pass
                except Exception:
                    # Skip a single broken table; continue other regions.
                    continue
            try:
                body = (body_page.extract_text() or "").strip()
            except Exception:
                body = ""
            if body:
                passages.append(PolicyPassage(text=body, page=index, section=None))
    if not passages:
        # Empty layout result — fall back rather than claiming structured success.
        return PassageExtraction(
            passages=_pdf_passages_pypdf2(content),
            structure_uncertain=True,
        )
    return PassageExtraction(passages=passages, structure_uncertain=False)


def _table_rows_to_markdown(rows) -> str:
    """Render extracted table rows as compact Markdown with stable columns."""

    if not rows:
        return ""
    cleaned: list[list[str]] = []
    for row in rows:
        if row is None:
            continue
        cells = [
            " ".join(str(cell).split()).strip() if cell is not None else ""
            for cell in row
        ]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return ""
    width = max(len(row) for row in cleaned)
    if width == 0:
        return ""
    normalized = [row + [""] * (width - len(row)) for row in cleaned]
    header = normalized[0]
    # When the first row is empty labels, synthesize column headers so values
    # stay aligned without inventing policy content.
    if not any(header):
        header = [f"col-{i}" for i in range(1, width + 1)]
        body_rows = normalized
    else:
        body_rows = normalized[1:]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in body_rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _pdf_passages_pypdf2(content: bytes) -> list[PolicyPassage]:
    try:
        from PyPDF2 import PdfReader
    except ImportError as exc:
        raise PolicyDocumentUnavailable("PDF extraction is not installed") from exc
    try:
        reader = PdfReader(io.BytesIO(content))
        passages = []
        for index, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                passages.append(PolicyPassage(text=text, page=index, section=None))
        return passages
    except PolicyDocumentUnavailable:
        raise
    except Exception as exc:
        raise PolicyDocumentError("the PDF could not be read") from exc


def _docx_passages(content: bytes) -> list[PolicyPassage]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            document = archive.read("word/document.xml")
    except (KeyError, zipfile.BadZipFile) as exc:
        raise PolicyDocumentError("the DOCX could not be read") from exc
    try:
        root = ElementTree.fromstring(document)
    except ElementTree.ParseError as exc:
        raise PolicyDocumentError("the DOCX could not be read") from exc
    paragraphs = []
    for paragraph in root.iter(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"
    ):
        text = " ".join(
            node.text.strip()
            for node in paragraph.iter(_WORD_TEXT)
            if node.text and node.text.strip()
        ).strip()
        if text:
            paragraphs.append(text)
    if not paragraphs:
        joined = " ".join(
            node.text.strip()
            for node in root.iter(_WORD_TEXT)
            if node.text and node.text.strip()
        ).strip()
        if joined:
            paragraphs = [joined]
    passages = []
    for index, text in enumerate(paragraphs, start=1):
        passages.append(
            PolicyPassage(
                text=text,
                page=None,
                section=f"section-{index}",
            )
        )
    return passages
