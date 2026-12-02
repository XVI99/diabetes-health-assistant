"""Real PDF bytes, strict page mapping and lossless table structures."""

import asyncio
import io
import json
import zipfile
from types import SimpleNamespace

import pymupdf
import pytest

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.documents.contracts import PDFCheckError
from diabetes_platform.infrastructure.documents.parser import DocumentParser
from diabetes_platform.infrastructure.documents.pdf_tools import PDFTools
from diabetes_platform.infrastructure.documents.structured import (
    apply_corrections,
    normalize_middle,
    parse_quality,
    read_result_archive,
)
from diabetes_platform.infrastructure.documents.tables import (
    continuation_candidates,
    parse_table,
)


def document(*texts, password=None):
    with pymupdf.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            if text:
                page.insert_text((50, 50), text)
        options = (
            {
                "encryption": pymupdf.PDF_ENCRYPT_AES_256,
                "owner_pw": "owner-test",
                "user_pw": password,
            }
            if password is not None
            else {}
        )
        return pdf.tobytes(**options)


def middle(page=0, html=None):
    return {
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "is_full_document": True,
        "metadata": {"producer": {"name": "mineru", "version": "4.0.12"}},
        "pages": [
            {
                "page_idx": page,
                "blocks": [
                    {
                        "type": "paragraph_title",
                        "level": 2,
                        "bbox": [0.1, 0.1, 0.8, 0.2],
                        "content": "Results",
                    },
                    {
                        "type": "table",
                        "content": [
                            {
                                "type": "table_body",
                                "content": html
                                or "<table><tr><th>Value</th></tr><tr><td>0</td></tr></table>",
                                "image_path": "images/table.jpg",
                            },
                            {"type": "table_caption", "content": "Table 1 (mmol/L)"},
                            {"type": "table_footnote", "content": "a: fasting"},
                        ],
                    },
                ],
            }
        ],
    }


@pytest.mark.parametrize("mode", ["auto", "structured"])
def test_invalid_pdf_rejected_before_remote(mode):
    class Never:
        async def parse(self, *args, **kwargs):
            pytest.fail("invalid PDF sent to remote")

    with pytest.raises(PDFCheckError) as error:
        asyncio.run(
            DocumentParser(Never()).parse(
                "fake.pdf", b"%PDF-not-real", parser_mode=mode
            )
        )
    assert error.value.code == "pdf_structure"


def test_real_pdf_render_blank_and_metadata():
    result = asyncio.run(PDFTools().prepare(document("Diabetes report", "")))
    report = result["report"]
    assert report["page_count"] == 2
    assert [p["classification"] for p in report["pages"]] == ["native_text", "blank"]
    assert all(p["rendered"] for p in report["pages"])
    assert report["pages"][0]["native_blocks"][0]["page"] == 1
    preview = asyncio.run(PDFTools().render(result["content"], 1))
    assert preview["content"].startswith(b"\x89PNG")


def test_password_states_and_canonical_no_password():
    pdf = document("Private PDF", password="secret-test")
    for password, code in [(None, "password_required"), ("wrong", "password_invalid")]:
        with pytest.raises(PDFCheckError) as error:
            asyncio.run(PDFTools().prepare(pdf, password))
        assert error.value.code == code
    result = asyncio.run(PDFTools().prepare(pdf, "secret-test"))
    assert result["report"]["password_removed"]
    with pymupdf.open(stream=result["content"]) as canonical:
        assert not canonical.needs_pass
    # Owner-only encrypted PDFs may open using an empty user password.
    assert (
        asyncio.run(PDFTools().prepare(document("Open text", password="")))["report"][
            "page_count"
        ]
        == 1
    )


def test_page_count_pixel_and_timeout_limits():
    pdf = document("one", "two")
    with pytest.raises(PDFCheckError) as error:
        asyncio.run(PDFTools(SimpleNamespace(pdf_max_pages=1)).prepare(pdf))
    assert error.value.code == "page_limit"
    tools = PDFTools(SimpleNamespace(pdf_max_pixels=100))
    with pytest.raises(PDFCheckError) as error:
        asyncio.run(tools.prepare(document("text")))
    assert error.value.code == "page_check"
    tools = PDFTools(SimpleNamespace(pdf_timeout_seconds=0.001))
    with pytest.raises(PDFCheckError) as error:
        asyncio.run(tools.prepare(pdf))
    assert error.value.code == "pdf_timeout"


def test_spans_empty_zero_units_and_crosspage_review():
    html = '<table><tr><th rowspan="2">Item</th><th colspan="2">Value</th></tr><tr><th>A</th><th>B</th></tr><tr><td>Glu</td><td>0</td><td></td></tr></table>'
    table = parse_table(html)
    assert table["rows"][2] == ["Glu", "0", ""]
    assert table["rows"][1][0] is None
    assert table["cells"][0]["rowspan"] == 2
    result = normalize_middle(
        middle(3, html), [{"name": "table.jpg", "path": "images/table.jpg"}]
    )
    assert result.pages[0]["page"] == 4
    assert result.images[0]["page"] == 4
    assert result.tables[0]["caption"].endswith("mmol/L)")
    assert result.tables[0]["footnotes"] == "a: fasting"
    candidates = continuation_candidates(
        [{**table, "id": "a", "page": 1}, {**table, "id": "b", "page": 2}]
    )
    assert candidates and candidates[0]["merged"] is False


def test_invalid_spans_and_script_not_indexed():
    assert parse_table(
        "<table><tr><td>safe<script>attack()</script></td></tr></table>"
    )["rows"] == [["safe"]]
    for html in [
        '<table><tr><td rowspan="0">bad</td></tr></table>',
        "<table><tr><td><table></table></td></tr></table>",
    ]:
        with pytest.raises(AppError):
            parse_table(html)


def test_unknown_mapping_blocked_and_missing_pages_detected():
    result = normalize_middle(middle(1), [])
    result.inspection = {"pages": [{"page": 1, "classification": "blank"}]}
    assert not parse_quality(result, 2)["blockers"]
    result.inspection = {}
    assert parse_quality(result, 2)["blockers"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("markdown.md", "Unknown mapping")
        archive.writestr("middle_json.json", json.dumps({"pages": []}))
    unknown = read_result_archive(buffer.getvalue())
    assert unknown.pages[0]["page"] is None
    assert parse_quality(unknown, 1)["blockers"]
    assert {a["name"] for a in unknown.artifacts} == {
        "mineru-output.zip",
        "mineru-middle.json",
        "mineru-original.md",
    }


def test_corrections_preserve_original_and_table_cells():
    result = normalize_middle(middle(), [])
    original = result.pages[0]["blocks"][1]["text"]
    apply_corrections(
        result,
        [{"block_id": "p1-b1", "text": "<table><tr><td>1.2 mmol/L</td></tr></table>"}],
    )
    assert result.tables[0]["rows"] == [["1.2 mmol/L"]]
    assert result.pages[0]["blocks"][1]["original_sha256"]
    assert original != result.pages[0]["blocks"][1]["text"]


def test_local_private_parser_rejects_missing_ocr_weights():
    tools = PDFTools(SimpleNamespace(pdf_tessdata_dir="missing-test-weights"))
    with pytest.raises(PDFCheckError) as error:
        asyncio.run(tools.private_parse(document("Some text"), {"ocr_mode": "ocr"}))
    assert error.value.code == "local_ocr_unavailable"


def test_selected_ocr_requires_actual_physical_mapping():
    class Remote:
        async def parse(
            self, filename, content, remote=None, on_remote=None, **options
        ):
            return normalize_middle(middle(0), [])

    with pytest.raises(AppError, match="原始页码"):
        asyncio.run(
            DocumentParser(Remote()).parse(
                "demo.pdf",
                document("one", "two"),
                parser_mode="structured",
                options={"ocr_pages": [2]},
            )
        )
