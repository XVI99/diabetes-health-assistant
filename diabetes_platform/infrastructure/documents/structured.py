"""Normalize the verified MinerU 4/docvortex middle schema without guessing page IDs."""

import copy
import hashlib
import io
import json
import math
import posixpath
import re
import zipfile
from itertools import pairwise

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.documents.contracts import ParsedDocument
from diabetes_platform.infrastructure.documents.package import read_markdown_package
from diabetes_platform.infrastructure.documents.tables import (
    continuation_candidates,
    parse_table,
)


def text_of(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(text_of(item) for item in value)
    if isinstance(value, dict):
        return text_of(value.get("content", ""))
    return ""


def children(block, kind):
    value = block.get("content", [])
    return (
        [item for item in value if isinstance(item, dict) and item.get("type") == kind]
        if isinstance(value, list)
        else []
    )


def _image_path(block):
    return block.get("image_path") or block.get("image_source") or ""


def render_blocks(blocks):
    pieces = []
    for block in blocks:
        kind = block["type"]
        if kind in {"header", "footer", "page_number"}:
            continue  # Raw blocks remain in provenance for human review.
        text = block.get("text", "")
        if kind in {"paragraph_title", "title", "heading"}:
            level = block.get("level")
            level = level if isinstance(level, int) and 1 <= level <= 6 else 2
            pieces.append("#" * level + " " + text)
        elif kind == "image":
            path = block.get("image_path", "")
            if path:
                caption = (
                    str(block.get("caption", ""))
                    .replace("[", "（")
                    .replace("]", "）")
                    .replace("\n", " ")
                )
                pieces.append(f"![{caption or '附图'}](<{path}>)")
            if block.get("caption"):
                pieces.append(block["caption"])
            if block.get("footnotes"):
                pieces.append(block["footnotes"])
        elif kind == "table":
            pieces.extend(
                part
                for part in (block.get("caption"), text, block.get("footnotes"))
                if part
            )
        elif text:
            pieces.append(text)
    return "\n\n".join(pieces)


def normalize_middle(data, image_records):
    if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
        return None
    # Only the verified schema has physical page_idx semantics. Unknown JSON is archived.
    if data.get("schema") != "docvortex.middle" or not str(
        data.get("schema_version", "")
    ).startswith("2."):
        return None
    pages, tables, warnings, seen, image_sources = [], [], [], set(), {}
    metadata = data.get("metadata", {})
    dimensions = {
        row["page_idx"]: row
        for row in data.get("extensions", {})
        .get("docvortex_layout", {})
        .get("pages", [])
        if isinstance(row, dict) and type(row.get("page_idx")) is int
    }
    for source_page in data["pages"]:
        index = source_page.get("page_idx")
        if type(index) is not int or index < 0 or index >= 10000 or index in seen:
            raise AppError("MinerU页码缺失、重复或非法", 502)
        seen.add(index)
        number = index + 1
        blocks = []
        raw_blocks = source_page.get("blocks", [])
        if len(raw_blocks) > 10000:
            raise AppError("MinerU单页内容块超限", 413)
        for position, raw in enumerate(raw_blocks):
            kind = str(raw.get("type", "unknown"))
            bbox = raw.get("bbox")
            if bbox is not None and (
                not isinstance(bbox, list)
                or len(bbox) != 4
                or any(
                    type(value) not in {int, float} or not math.isfinite(value)
                    for value in bbox
                )
                or bbox[2] < bbox[0]
                or bbox[3] < bbox[1]
            ):
                raise AppError("MinerU内容块坐标非法", 502)
            block = {
                "id": f"p{number}-b{position}",
                "page": number,
                "type": kind,
                "bbox": bbox,
                "coordinate_space": "normalized"
                if bbox and all(0 <= n <= 1 for n in bbox)
                else "unknown",
                "order": position,
                "text": text_of(raw),
                "level": raw.get("level"),
                "origin": "mineru",
            }
            if kind in {"table", "image"}:
                bodies = children(raw, kind + "_body")
                body = bodies[0] if bodies else raw
                captions = children(raw, kind + "_caption")
                footnotes = children(raw, kind + "_footnote")
                block["caption"] = "\n".join(
                    text_of(value) for value in captions
                ) or "\n".join(text_of(value) for value in raw.get("captions", []))
                block["footnotes"] = "\n".join(
                    text_of(value) for value in footnotes
                ) or "\n".join(text_of(value) for value in raw.get("footnotes", []))
                block["image_path"] = _image_path(body)
                block["text"] = text_of(body) if kind == "table" else ""
                if block["image_path"]:
                    if posixpath.normpath(block["image_path"]) in image_sources:
                        warnings.append(
                            "同一图片在多个位置出现，保留引用且不猜测唯一位置"
                        )
                    image_sources.setdefault(
                        posixpath.normpath(block["image_path"]), []
                    ).append(block)
            if kind == "table":
                try:
                    table = (
                        parse_table(block["text"])
                        if "<table" in block["text"].lower()
                        else {
                            "rows": [],
                            "cells": [],
                            "header_signature": [],
                            "review_status": "pending",
                        }
                    )
                    table.update(
                        {
                            "id": block["id"],
                            "page": number,
                            "bbox": bbox,
                            "coordinate_space": block["coordinate_space"],
                            "raw_html": block["text"],
                            "caption": block["caption"],
                            "footnotes": block["footnotes"],
                            "image_path": block["image_path"],
                            "origin": "mineru",
                        }
                    )
                    tables.append(table)
                    if not table["rows"]:
                        warnings.append(f"第{number}页表格未恢复可校验行列，需对照原图")
                except AppError:
                    warnings.append(f"第{number}页表格结构异常，保留原文待复核")
                    tables.append(
                        {
                            "id": block["id"],
                            "page": number,
                            "raw_html": block["text"],
                            "rows": [],
                            "header_signature": [],
                            "review_status": "invalid_structure",
                        }
                    )
            blocks.append(block)
        pages.append(
            {
                "page": number,
                "text": render_blocks(blocks),
                "blocks": blocks,
                "parser": "mineru_middle_v2",
                "dimensions": dimensions.get(index),
                "mapping": "physical_page_idx",
                "notice": "章节、表格及图文仍须对照原件审核",
            }
        )
    pages.sort(key=lambda page: page["page"])
    images = []
    for image in image_records:
        image = dict(image)
        path = posixpath.normpath(str(image.get("path") or image.get("name", "")))
        matches = image_sources.get(path, [])
        if len(matches) == 1:
            match = matches[0]
            image.update(
                page=match["page"],
                bbox=match["bbox"],
                source_block_id=match["id"],
                original_caption=match.get("caption", ""),
                role="table_crop" if match["type"] == "table" else "figure",
            )
        images.append(image)
    producer = metadata.get("producer", {})
    return ParsedDocument(
        pages,
        images,
        tables=tables,
        warnings=warnings,
        provenance={
            "schema": data.get("schema"),
            "schema_version": data.get("schema_version"),
            "producer": producer,
            "page_count": metadata.get("document", {}).get("page_count"),
            "is_full_document": data.get("is_full_document"),
            "parse_mode": data.get("extensions", {})
            .get("mineru", {})
            .get("parse_mode"),
            "table_continuations": continuation_candidates(tables),
        },
    )


def read_result_archive(content):
    markdown, images, _ = read_markdown_package(content, parser_archive=True)
    middle = None
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        candidates = [
            entry
            for entry in archive.infolist()
            if posixpath.basename(entry.filename) == "middle_json.json"
        ]
        if len(candidates) > 1:
            raise AppError("结果包包含多个结构主文件", 502)
        if candidates:
            try:
                middle = json.loads(archive.read(candidates[0]).decode("utf-8-sig"))
            except (ValueError, UnicodeError, RecursionError):
                raise AppError("MinerU结构JSON无法读取", 502) from None
    normalized = normalize_middle(middle, images) if middle else None
    if normalized is None:
        normalized = ParsedDocument(
            [
                {
                    "page": None,
                    "text": markdown or "",
                    "parser": "mineru_v1",
                    "notice": "服务未提供已支持的页级结构；页码未知，不伪造映射",
                }
            ],
            images,
            warnings=["缺少可靠逐页结构，请升级服务或补充页级结果"],
        )
    normalized.artifacts.append(
        {
            "name": "mineru-output.zip",
            "media_type": "application/zip",
            "content": content,
        }
    )
    if middle:
        normalized.artifacts.append(
            {
                "name": "mineru-middle.json",
                "media_type": "application/json",
                "content": json.dumps(
                    middle, ensure_ascii=False, allow_nan=False
                ).encode(),
            }
        )
    if markdown:
        normalized.artifacts.append(
            {
                "name": "mineru-original.md",
                "media_type": "text/markdown",
                "content": markdown.encode(),
            }
        )
    return normalized


def apply_corrections(result, corrections):
    result.pages = copy.deepcopy(result.pages)
    lookup = {
        block["id"]: block for page in result.pages for block in page.get("blocks", [])
    }
    for correction in corrections:
        block = lookup.get(correction["block_id"])
        if block is None:
            raise AppError("修正内容块不存在，请核对当前解析版本", 422)
        original = block["text"]
        expected = correction.get("expected_sha256")
        if expected and expected != hashlib.sha256(original.encode()).hexdigest():
            raise AppError("重新解析的内容块已变化，请基于新版本重新核对修正", 409)
        block.update(
            text=correction["text"],
            origin="human_corrected",
            original_sha256=hashlib.sha256(original.encode()).hexdigest(),
        )
        if block["type"] == "table":
            details = parse_table(block["text"])
            for table in result.tables:
                if table["id"] == block["id"]:
                    table.update(
                        details, raw_html=block["text"], origin="human_corrected"
                    )
    for page in result.pages:
        if page.get("blocks") is not None:
            page["text"] = render_blocks(page["blocks"])
    result.provenance["corrections"] = corrections
    return result


def parse_quality(result, expected_pages=None):
    blockers, warnings = [], list(result.warnings)
    numbers = [page.get("page") for page in result.pages]
    if expected_pages is not None and all(number is not None for number in numbers):
        missing = sorted(set(range(1, expected_pages + 1)) - set(numbers))
        extra = sorted(set(numbers) - set(range(1, expected_pages + 1)))
        blank = {
            row["page"]
            for row in result.inspection.get("pages", [])
            if row.get("classification") == "blank"
        }
        if set(missing) - blank or extra:
            blockers.append("解析页数与原文件不一致，存在漏页或非法页码")
    elif expected_pages:
        blockers.append("PDF缺少可靠逐页来源映射，须重新解析后发布")
    for page in result.pages:
        text = page.get("text", "")
        if result.provenance.get("parse_mode") == "ocr" and re.search(r"\d", text):
            warnings.append(
                f"第{page.get('page')}页为OCR识别且包含数值，须核对小数点、单位及原图"
            )
        if text.count("\ufffd") / max(1, len(text)) > 0.01:
            blockers.append(f"第{page.get('page')}页存在大量乱码，需重新识别或修正")
        if re.search(r"(?<![A-Za-z0-9])[0-9]+[OoIl][0-9]+(?![A-Za-z0-9])", text):
            warnings.append(f"第{page.get('page')}页存在数字与字母混淆候选，须核对原图")
        blocks = page.get("blocks", [])
        indices = [block["order"] for block in blocks]
        if indices != sorted(indices):
            blockers.append("内容块顺序与解析器顺序不一致")
        positioned = [
            b
            for b in blocks
            if b.get("bbox") and b["type"] in {"text", "paragraph_title"}
        ]
        # A possible column interleave is a review prompt, never an automatic reorder.
        switches = sum(
            a["bbox"][0]
            > b["bbox"][0] + (0.2 if a.get("coordinate_space") == "normalized" else 100)
            and abs(a["bbox"][1] - b["bbox"][1])
            < (0.05 if a.get("coordinate_space") == "normalized" else 40)
            for a, b in pairwise(positioned)
        )
        if switches >= 2:
            warnings.append(
                f"第{page.get('page')}页存在双栏交错候选，须对照原图核对阅读顺序"
            )
        heading_levels = [
            block.get("level")
            for block in blocks
            if block["type"] in {"heading", "title", "paragraph_title"}
        ]
        if any(
            type(level) is not int or not 1 <= level <= 6 for level in heading_levels
        ):
            warnings.append(f"第{page.get('page')}页存在未确认标题层级")
    for table in result.tables:
        if table.get("review_status") == "invalid_structure":
            blockers.append(f"表格{table['id']}行列结构异常")
    if result.provenance.get("table_continuations"):
        warnings.append("存在跨页表格候选，尚未自动合并，需人工确认")
    return {
        "blockers": list(dict.fromkeys(blockers)),
        "warnings": list(dict.fromkeys(warnings)),
        "human_review_required": True,
        "table_count": len(result.tables),
        "physical_pages": expected_pages,
        "mapped_pages": sum(n is not None for n in numbers),
    }
