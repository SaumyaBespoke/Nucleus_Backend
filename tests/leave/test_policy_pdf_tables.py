"""Synthetic PDF table extraction and policy grounding regressions.

Fixtures are generated in-process. They do not use production policy values
from any live Drive document.
"""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from services.ai.leave import policy_qa
from services.leave.policy_document_service import (
    PolicyDocumentDetail,
    PolicyPassage,
    extract_passages,
    extract_passages_result,
    extract_text,
)

_PDF = "application/pdf"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _table_pdf(*, body: str, rows: list[list[str]], page_size=(400, 300)) -> bytes:
    pytest.importorskip("reportlab")
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=page_size, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    styles = getSampleStyleSheet()
    story = [
        Paragraph(body, styles["Normal"]),
        Spacer(1, 12),
        Table(
            rows,
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            ),
        ),
    ]
    doc.build(story)
    return buffer.getvalue()


def _plain_pdf(text: str) -> bytes:
    """Minimal single-line PDF compatible with existing extraction tests."""
    from PyPDF2 import PdfWriter
    from PyPDF2.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    writer.add_blank_page(width=300, height=144)
    page = writer.pages[0]
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 18 Tf 72 72 Td ({text}) Tj ET".encode("utf-8"))
    stream_ref = writer._add_object(stream)
    resources = DictionaryObject()
    font = DictionaryObject()
    font_ref = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    font[NameObject("/F1")] = font_ref
    resources[NameObject("/Font")] = font
    page[NameObject("/Resources")] = resources
    page[NameObject("/Contents")] = stream_ref
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _docx(text: str) -> bytes:
    import zipfile

    document = (
        "<?xml version='1.0' encoding='UTF-8'?>"
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


@pytest.fixture
def entitlement_table_pdf():
    return _table_pdf(
        body="Synthetic leave annexure for extraction tests only.",
        rows=[
            ["Leave Type", "Entitlement"],
            ["Alpha Leave", "11 days"],
            ["Beta Leave", "22 days"],
        ],
    )


def test_table_row_fidelity_and_page_refs(entitlement_table_pdf):
    pytest.importorskip("pdfplumber")
    result = extract_passages_result(entitlement_table_pdf, _PDF)
    assert result.structure_uncertain is False
    table_passages = [p for p in result.passages if (p.section or "").startswith("table-")]
    assert table_passages, "expected at least one table section"
    assert all(p.page == 1 for p in table_passages)
    joined = "\n".join(p.text for p in table_passages)
    assert "Alpha Leave" in joined and "11 days" in joined
    assert "Beta Leave" in joined and "22 days" in joined
    # Row pairing: Alpha stays with 11, Beta with 22 on their Markdown rows.
    alpha_row = next(line for line in joined.splitlines() if "Alpha Leave" in line)
    beta_row = next(line for line in joined.splitlines() if "Beta Leave" in line)
    assert "11 days" in alpha_row
    assert "22 days" not in alpha_row
    assert "22 days" in beta_row
    assert "11 days" not in beta_row


def test_no_cross_cell_value_leakage(entitlement_table_pdf):
    pytest.importorskip("pdfplumber")
    passages = extract_passages(entitlement_table_pdf, _PDF)
    table_text = "\n".join(p.text for p in passages if (p.section or "").startswith("table-"))
    for line in table_text.splitlines():
        if "Alpha Leave" in line:
            assert "22 days" not in line
        if "Beta Leave" in line:
            assert "11 days" not in line


def test_body_text_not_duplicated_into_free_text(entitlement_table_pdf):
    pytest.importorskip("pdfplumber")
    passages = extract_passages(entitlement_table_pdf, _PDF)
    body = [p for p in passages if not (p.section or "").startswith("table-")]
    tables = [p for p in passages if (p.section or "").startswith("table-")]
    assert body, "expected non-table body text"
    assert any("Synthetic leave annexure" in p.text for p in body)
    body_joined = "\n".join(p.text for p in body)
    # Body should not re-list the full Markdown table.
    assert body_joined.count("Alpha Leave") <= 1
    assert "| Entitlement |" not in body_joined or not tables


def test_plain_pdf_and_docx_compatibility():
    assert extract_text(_plain_pdf("Leave Policy"), _PDF) == "Leave Policy"
    assert extract_text(_docx("Maternity leave"), _DOCX) == "Maternity leave"
    pdf_passages = extract_passages(_plain_pdf("Leave Policy"), _PDF)
    assert pdf_passages[0].page == 1
    docx_passages = extract_passages(_docx("Maternity leave"), _DOCX)
    assert docx_passages[0].section == "section-1"


def test_pypdf2_fallback_marks_structure_uncertain(monkeypatch):
    payload = _plain_pdf("Fallback Policy")

    def boom(_content):
        raise RuntimeError("layout failed")

    monkeypatch.setattr(
        "services.leave.policy_document_service._pdf_extraction_pdfplumber",
        boom,
    )
    result = extract_passages_result(payload, _PDF)
    assert result.structure_uncertain is True
    assert any("Fallback Policy" in p.text for p in result.passages)


def test_table_question_ranking_prefers_table_sections():
    detail = PolicyDocumentDetail(
        file_id="f1",
        name="Synthetic.pdf",
        mime_type=_PDF,
        modified_at=None,
        text="",
        passages=(
            PolicyPassage(text="Long narrative about holidays " * 40, page=1, section=None),
            PolicyPassage(
                text="| Leave Type | Entitlement |\n| --- | --- |\n| Alpha Leave | 11 days |",
                page=2,
                section="table-1",
            ),
        ),
        structure_uncertain=False,
    )
    views, truncated, _omitted = policy_qa._select_passages(
        detail,
        "What does the entitlement table list for Alpha Leave?",
    )
    assert views
    assert views[0].get("section") == "table-1"
    assert views[0].get("page") == 2
    assert truncated is False


def test_policy_guidance_requires_abstention_when_uncertain_or_truncated():
    uncertain = policy_qa._policy_guidance(structure_uncertain=True, truncated=False)
    assert "structure_uncertain" in uncertain
    assert "abstain" in uncertain.casefold() or "Do not guess" in uncertain
    assert "open_leave_policy_document" in uncertain

    truncated = policy_qa._policy_guidance(structure_uncertain=False, truncated=True)
    assert "truncated is true" in truncated
    assert "omitted" in truncated.casefold()

    normal = policy_qa._policy_guidance(structure_uncertain=False, truncated=False)
    assert "clearly associates" in normal
    assert "open_leave_policy_document" in normal


def test_policy_content_result_surfaces_uncertainty(monkeypatch):
    detail = PolicyDocumentDetail(
        file_id="file-1",
        name="Synthetic.pdf",
        mime_type=_PDF,
        modified_at="2026-01-01T00:00:00Z",
        text="garbled",
        passages=(PolicyPassage(text="garbled columns", page=1, section=None),),
        structure_uncertain=True,
    )
    monkeypatch.setattr(policy_qa, "resolve_policy_file_id", lambda *a, **k: "file-1")
    monkeypatch.setattr(policy_qa, "load_policy_detail", lambda *a, **k: detail)
    policy_qa.bind_policy_cache({})
    result = policy_qa.policy_content_result(
        SimpleNamespace(),
        SimpleNamespace(),
        question="How many days is Zeta Leave?",
    )
    assert result["structure_uncertain"] is True
    assert "structure_uncertain" in result["guidance"]
    assert "open_leave_policy_document" in result["guidance"]
