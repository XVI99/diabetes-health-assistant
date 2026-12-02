"""Real MinerU acceptance on explicitly labelled public-document page samples.

Does not publish medical evidence or change the application's knowledge database.
The samples are derivatives; source physical-page selections are recorded separately.
"""

import asyncio
import hashlib
import json
import time

import pymupdf

from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.infrastructure.documents.mineru import (
    MinerUClient,
    RemotePending,
)
from diabetes_platform.infrastructure.documents.parser import DocumentParser
from diabetes_platform.infrastructure.documents.pdf_tools import PDFTools


async def main():
    settings = Settings()
    out = ROOT / "artifacts/pdf-parser-upgrade/corpus"
    out.mkdir(parents=True, exist_ok=True)
    parser = DocumentParser(
        MinerUClient(
            settings.mineru_url,
            settings.mineru_api_key,
            settings.mineru_tier,
            total_timeout=120,
        ),
        PDFTools(settings),
    )
    corpus = ROOT / "doc/配套数据/公共知识库资料_20261027"
    sources = [
        next(corpus.glob("01_*/P04_*.pdf")),
        next(corpus.glob("02_*/G15_*.pdf")),
        next(corpus.glob("03_*/H01_*.pdf")),
    ]
    report = {
        "status": "running",
        "publication": False,
        "scope": "public_document_page_samples",
        "documents": [],
    }

    def checkpoint():
        (out / "verification.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    for source in sources:
        source_bytes = source.read_bytes()
        with pymupdf.open(stream=source_bytes) as original:
            # First two non-cover pages of each source, always recorded as a sample.
            indices = list(
                range(min(1, original.page_count - 1), min(3, original.page_count))
            )
            with pymupdf.open() as sample:
                for index in indices:
                    sample.insert_pdf(original, from_page=index, to_page=index)
                content = sample.tobytes()
                sample[0].get_pixmap(dpi=100).save(out / (source.stem + "-source.png"))
            original_pages = original.page_count
        (out / (source.stem + "-sample.pdf")).write_bytes(content)
        remote = None
        started = time.monotonic()

        async def remember(value):
            nonlocal remote
            remote = value

        for attempt in range(8):
            try:
                result = await parser.parse(
                    source.stem + "-sample.pdf",
                    content,
                    remote,
                    remember,
                    parser_mode="structured",
                )
                break
            except RemotePending as pending:
                remote = pending.remote
                await asyncio.sleep(1)
        else:
            raise RuntimeError("真实语料解析未在验收时间内结束，保留远端句柄")
        assert {p["page"] for p in result.pages} == set(range(1, len(indices) + 1))
        assert not result.provenance["quality"]["blockers"], result.provenance[
            "quality"
        ]
        for artifact in result.artifacts:
            (out / (source.stem + "-" + artifact["name"])).write_bytes(
                artifact["content"]
            )
        row = {
            "source": str(source.relative_to(ROOT)),
            "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
            "source_page_count": original_pages,
            "source_physical_pages_sampled": [i + 1 for i in indices],
            "sample_pages": len(result.pages),
            "blocks": sum(len(p.get("blocks", [])) for p in result.pages),
            "tables": len(result.tables),
            "images": len(result.images),
            "provenance": result.provenance,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }
        (out / (source.stem + "-normalized.json")).write_text(
            json.dumps(
                {
                    "pages": result.pages,
                    "tables": result.tables,
                    "inspection": result.inspection,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        report["documents"].append(row)
        checkpoint()
        print(
            json.dumps(
                {
                    "completed": source.name,
                    "pages": len(result.pages),
                    "tables": len(result.tables),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    # Confirm page_range returns original physical index 2, not re-numbered page 1.
    fixture = (ROOT / "examples/knowledge_import/scanned-guide.pdf").read_bytes()
    with pymupdf.open(stream=fixture) as original, pymupdf.open() as sample:
        sample.insert_pdf(original)
        sample.insert_pdf(original)
        content = sample.tobytes()
    remote = None
    for attempt in range(8):
        try:
            result = await parser.parse(
                "two-page-synthetic.pdf",
                content,
                remote,
                remember,
                parser_mode="structured",
                options={"ocr_pages": [2]},
            )
            break
        except RemotePending as pending:
            remote = pending.remote
            await asyncio.sleep(1)
    else:
        raise RuntimeError("指定页OCR验收超时")
    assert result.provenance["ocr_retries"] == [{"page": 2, "mode": "ocr"}]
    assert {p["page"] for p in result.pages} == {1, 2}
    assert any(a["name"].startswith("ocr-page-2-") for a in result.artifacts)
    report["selected_page_ocr_physical_mapping_verified"] = True
    report["status"] = "passed"
    checkpoint()
    print(
        json.dumps(
            {"status": "passed", "documents": len(sources), "selected_page_ocr": True}
        ),
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
