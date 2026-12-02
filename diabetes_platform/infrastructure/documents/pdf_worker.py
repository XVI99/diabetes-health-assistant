"""CPU PDF inspection in a disposable process. Never writes document plaintext to disk."""
# ruff: noqa: BLE001 - Isolated untrusted-parser boundary; only safe error types leave this process.

import hashlib
import io
import logging
import math
import warnings


def _limits():
    # POSIX hard address-space cap. Windows memory is monitored by the parent.
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024 * 1024, 1536 * 1024 * 1024))
    except (ImportError, ValueError, OSError):
        pass


def _issue(code, page=None, **extra):
    return {"code": code, "page": page, **extra}


def inspect_pdf(content, password, options):
    import pymupdf
    from pypdf import PdfReader

    report = {
        "sha256": hashlib.sha256(content).hexdigest(),
        "size": len(content),
        "page_count": 0,
        "pages": [],
        "blockers": [],
        "warnings": [],
        "pdf_version": None,
        "tools": {"pymupdf": pymupdf.VersionBind},
        "password_removed": False,
    }
    if not content or len(content) > options["max_bytes"]:
        return {
            "error": "file_size",
            "message": "PDF须非空且不超过上传上限",
            "report": report,
        }
    # Header is a hint; actual format is determined by both parsers.
    reader = None
    diagnostics = []

    class SafeDiagnostics(logging.Handler):
        def emit(self, record):
            diagnostics.append(record.levelname)  # Never retain document text.

    logger = logging.getLogger("pypdf")
    handler = SafeDiagnostics()
    logger.addHandler(handler)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            reader = PdfReader(io.BytesIO(content), strict=False)
        report["pdf_version"] = reader.pdf_header
        encrypted = reader.is_encrypted
        if encrypted and not reader.decrypt(password or ""):
            return {
                "error": "password_invalid" if password else "password_required",
                "message": "PDF密码不正确" if password else "PDF需要打开密码",
                "report": report,
            }
        count = len(reader.pages)
        if count < 1 or count > options["max_pages"]:
            return {
                "error": "page_limit",
                "message": "PDF页数为空或超过配置上限",
                "report": report,
            }
        for index, page in enumerate(reader.pages):
            # Force lazy page-object access without extracting huge text streams here.
            if not page.get("/MediaBox") and not page.mediabox:
                report["blockers"].append(_issue("missing_page_box", index + 1))
    except Exception as error:
        # PDF content/errors must not reach worker stderr or application logs.
        return {
            "error": "pdf_structure",
            "message": "PDF结构无法读取，需复核或重新上传",
            "error_type": type(error).__name__,
            "report": report,
        }
    finally:
        logger.removeHandler(handler)
        if diagnostics:
            report["warnings"].append(
                _issue("pypdf_recovery_diagnostics", count=len(diagnostics))
            )
        if reader is not None:
            reader.close()
    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            if document.needs_pass and not document.authenticate(password or ""):
                return {
                    "error": "password_invalid",
                    "message": "PDF未成功解锁",
                    "report": report,
                }
            if document.page_count != count:
                report["blockers"].append(_issue("page_count_disagreement"))
            report["page_count"] = document.page_count
            if document.is_repaired:
                report["warnings"].append(_issue("pdf_repaired_by_mupdf"))
            canonical = (
                document.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE)
                if encrypted
                else content
            )
            report["password_removed"] = bool(encrypted)
            total_characters = 0
            images = []
            image_bytes = 0
            for index in range(document.page_count):
                number = index + 1
                try:
                    page = document.load_page(index)
                    rect = page.rect
                    width, height = float(rect.width), float(rect.height)
                    if (
                        not all(
                            math.isfinite(value) and value > 0
                            for value in (width, height)
                        )
                        or width * height > options["max_pixels"]
                    ):
                        report["blockers"].append(_issue("page_render_limit", number))
                        continue
                    # Explicit render: successfully reading /Pages alone is insufficient.
                    pixmap = page.get_pixmap(dpi=72, alpha=False)
                    text = page.get_text("text", sort=False).strip()
                    total_characters += len(text)
                    if total_characters > options["max_characters"]:
                        return {
                            "error": "text_limit",
                            "message": "PDF文字超过处理上限",
                            "report": report,
                        }
                    blocks = []
                    for position, block in enumerate(page.get_text("blocks")):
                        if len(block) > 6 and block[6] == 0:
                            blocks.append(
                                {
                                    "id": f"p{number}-native-{position}",
                                    "type": "text",
                                    "order": position,
                                    "page": number,
                                    "bbox": list(block[:4]),
                                    "text": block[4],
                                    "coordinate_space": "points",
                                }
                            )
                    image_info = page.get_image_info()
                    for image_index, image in enumerate(page.get_images(full=True)):
                        extracted = document.extract_image(image[0])
                        image_bytes += len(extracted["image"])
                        if image_bytes > 24 * 1024 * 1024 or len(images) >= 500:
                            return {
                                "error": "image_limit",
                                "message": "PDF内嵌图片超过处理上限",
                                "report": report,
                            }
                        images.append(
                            {
                                "page": number,
                                "name": f"page-{number}-image-{image_index}.{extracted['ext']}",
                                "content": extracted["image"],
                            }
                        )
                    coverage = min(
                        1.0,
                        sum(
                            max(0, pymupdf.Rect(item["bbox"]).get_area())
                            for item in image_info
                        )
                        / rect.get_area(),
                    )
                    drawings = (
                        page.get_drawings() if not text and not image_info else []
                    )
                    blank = not text and not image_info and not drawings
                    classification = (
                        "blank"
                        if blank
                        else "scan_candidate"
                        if not text and (coverage >= 0.35 or len(drawings) > 20)
                        else "no_text_review"
                        if not text
                        else "mixed"
                        if coverage > 0.35
                        else "native_text"
                    )
                    row = {
                        "page": number,
                        "width": width,
                        "height": height,
                        "rendered": True,
                        "render_size": [pixmap.width, pixmap.height],
                        "text": text,
                        "character_count": len(text),
                        "classification": classification,
                        "image_coverage": round(coverage, 4),
                        "native_blocks": blocks,
                    }
                    if text.count("\ufffd"):
                        row["text_replacement_ratio"] = text.count("\ufffd") / max(
                            1, len(text)
                        )
                        report["warnings"].append(
                            _issue("native_text_encoding", number)
                        )
                    # Secondary text-table extraction only; not OCR or a ground truth.
                    row["table_candidates"] = []
                    if options.get("tables", True) and text:
                        try:
                            for table_index, table in enumerate(
                                page.find_tables().tables
                            ):
                                rows = table.extract()
                                if len(rows) > 500 or any(len(r) > 100 for r in rows):
                                    raise ValueError("table_limit")
                                row["table_candidates"].append(
                                    {
                                        "id": f"p{number}-native-table-{table_index}",
                                        "page": number,
                                        "bbox": list(table.bbox),
                                        "rows": rows,
                                        "source": "pymupdf_candidate",
                                        "review_status": "pending",
                                    }
                                )
                        except Exception:
                            report["warnings"].append(
                                _issue("native_table_detection_failed", number)
                            )
                    report["pages"].append(row)
                except Exception as error:
                    report["blockers"].append(
                        _issue(
                            "page_unreadable", number, error_type=type(error).__name__
                        )
                    )
            if report["blockers"]:
                return {
                    "error": "page_check",
                    "message": "PDF存在异常页面，请核对预检结果",
                    "report": report,
                }
            report["canonical_sha256"] = hashlib.sha256(canonical).hexdigest()
            return {"content": canonical, "report": report, "images": images}
    except Exception as error:
        return {
            "error": "pdf_render",
            "message": "PDF无法渲染，需复核或重新上传",
            "error_type": type(error).__name__,
            "report": report,
        }


def render_page(content, page_number, options):
    import pymupdf

    with pymupdf.open(stream=content, filetype="pdf") as document:
        if document.needs_pass:
            return {"error": "password_required", "message": "请先解锁PDF"}
        if not 1 <= page_number <= document.page_count:
            return {"error": "page_range", "message": "页码超出范围"}
        page = document.load_page(page_number - 1)
        dpi = options.get("dpi", 144)
        scale = dpi / 72
        if page.rect.get_area() * scale * scale > options["max_pixels"]:
            return {"error": "page_render_limit", "message": "页面渲染像素超过上限"}
        return {
            "content": page.get_pixmap(dpi=dpi, alpha=False).tobytes("png"),
            "page": page_number,
        }


def private_parse(content, payload, options):
    """Local-only parsing: no document files, subprocess OCR binaries or cloud APIs."""
    from pathlib import Path

    import pymupdf

    prepared = inspect_pdf(content, payload.get("password"), options)
    if "error" in prepared:
        return prepared
    report = prepared["report"]
    selected = set(payload.get("ocr_pages", []))
    if any(type(n) is not int or not 1 <= n <= report["page_count"] for n in selected):
        return {"error": "page_range", "message": "OCR页码超出原文件范围"}
    pages, tables = [], []
    with pymupdf.open(stream=prepared["content"], filetype="pdf") as document:
        for row in report["pages"]:
            page = document[row["page"] - 1]
            needs_ocr = row["page"] in selected or (
                payload.get("ocr_mode") == "ocr"
                or payload.get("ocr_mode", "auto") == "auto"
                and (
                    row["classification"]
                    in {"scan_candidate", "no_text_review", "mixed"}
                    or row.get("text_replacement_ratio", 0) > 0.01
                )
            )
            blocks = row["native_blocks"]
            text = row["text"]
            if needs_ocr and row["classification"] != "blank":
                tessdata = Path(options["tessdata_dir"])
                languages = options["ocr_languages"]
                if not all(
                    (tessdata / (lang + ".traineddata")).is_file()
                    for lang in languages.split("+")
                ):
                    return {
                        "error": "local_ocr_unavailable",
                        "message": "本地OCR语言权重缺失，请安装后重试；未向外部服务发送资料",
                    }
                dpi = 150
                if page.rect.get_area() * (dpi / 72) ** 2 > options["max_pixels"]:
                    return {
                        "error": "page_render_limit",
                        "message": "OCR渲染超过像素上限",
                    }
                textpage = page.get_textpage_ocr(
                    language=languages, dpi=dpi, full=True, tessdata=str(tessdata)
                )
                text = page.get_text("text", textpage=textpage, sort=True)
                blocks = [
                    {
                        "id": f"p{row['page']}-ocr-{i}",
                        "type": "text",
                        "page": row["page"],
                        "bbox": list(b[:4]),
                        "text": b[4],
                        "order": i,
                        "coordinate_space": "points",
                    }
                    for i, b in enumerate(page.get_text("blocks", textpage=textpage))
                    if b[6] == 0
                ]
                report["warnings"].append(
                    _issue("ocr_requires_numeric_review", row["page"])
                )
                if not text.strip():
                    report["warnings"].append(_issue("ocr_empty_result", row["page"]))
            pages.append(
                {
                    "page": row["page"],
                    "text": text,
                    "blocks": blocks,
                    "parser": "pymupdf_tesseract" if needs_ocr else "pymupdf_native",
                }
            )
            tables.extend(row["table_candidates"])
    if sum(len(p["text"]) for p in pages) > options["max_characters"]:
        return {"error": "text_limit", "message": "识别文字超过处理上限"}
    return {
        "pages": pages,
        "tables": tables,
        "inspection": report,
        "provenance": {
            "processor": "local_pymupdf",
            "version": pymupdf.VersionBind,
            "cloud_processing": False,
            "human_review_required": True,
            "table_note": "原生文字表格为候选；扫描表格保留OCR文本，需对照原件核对行列、数值和单位",
        },
    }


def run_worker(connection, action, content, payload, options):
    _limits()
    # Native PDF diagnostics are not a safe application log channel.
    logging.getLogger("pypdf").handlers = [logging.NullHandler()]
    logging.getLogger("pypdf").propagate = False
    try:
        import pymupdf

        pymupdf.TOOLS.mupdf_display_errors(False)
        pymupdf.TOOLS.mupdf_display_warnings(False)
        if action == "inspect":
            result = inspect_pdf(content, payload, options)
        elif action == "private_parse":
            result = private_parse(content, payload, options)
        else:
            result = render_page(content, payload, options)
        connection.send(result)
    except BaseException as error:
        connection.send(
            {
                "error": "pdf_worker",
                "message": "PDF处理进程失败",
                "error_type": type(error).__name__,
            }
        )
    finally:
        connection.close()
