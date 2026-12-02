# 模块说明：文档解析器——把上传的文档统一解析成"页数组 + 图片数组"。
# 公共资料分流：文本本地读取；PDF统一预检后选择PyMuPDF文字抽取或MinerU结构/OCR解析。
# 个人PDF使用独立授权的PersonalParsingService，不进入本公共解析器。
# 断点续跑：remote/on_remote 参数携带 MinerU 远端任务状态，进程重启后可接着上次的进度继续。

import asyncio  # 标准库：to_thread 把同步 PDF 解析放线程池
from pathlib import Path  # 标准库：取文件扩展名

from langchain_core.documents import (
    Document,
)  # langchain 文档对象：这里仅用作结构化载体（page_content + metadata）

from diabetes_platform.core.errors import (
    AppError,
)  # 项目自定义应用异常（携带 HTTP 状态码）
from diabetes_platform.infrastructure.documents.contracts import (
    ParsedDocument,
    parsed_document,
)
from diabetes_platform.infrastructure.documents.package import read_markdown_package
from diabetes_platform.infrastructure.documents.pdf_tools import PDFTools
from diabetes_platform.infrastructure.documents.structured import (
    apply_corrections,
    parse_quality,
)


class DocumentParser:  # 文档解析：按类型分流，统一输出 {page,text,parser} 页结构
    def __init__(
        self, mineru, pdf_tools=None
    ):  # mineru：MinerU OCR 客户端（扫描/图片类内容的兜底解析通道）
        self.mineru = mineru  # 保存引用
        self.pdf = pdf_tools or PDFTools()

    async def parse(
        self,
        filename,
        content,
        remote=None,
        on_remote=None,
        parser_mode="auto",
        options=None,
    ):  # 解析入口：filename 判类型；content 字节；remote 恢复远端任务用；on_remote 回调上报新远端状态
        suffix = Path(filename).suffix.lower()  # 扩展名转小写（.PDF 与 .pdf 同等对待）
        if parser_mode not in {"auto", "structured"}:
            raise AppError("解析方式只允许auto或structured", 422)
        if remote is not None and suffix != ".pdf":
            return await self.mineru.parse(
                filename, content, remote, on_remote
            )  # remote=上次进度，on_remote=状态更新回调
        if suffix == ".zip":
            text, images, markdown_path = await asyncio.to_thread(
                read_markdown_package, content
            )
            return [
                {
                    "page": None,
                    "text": text,
                    "parser": "markdown_zip",
                    "source_path": markdown_path,
                }
            ], images
        if suffix in {".txt", ".md"}:  # 文本类：本地直接解码，零成本
            try:
                document = Document(
                    page_content=content.decode("utf-8-sig"),
                    metadata={"page": None, "parser": "utf8"},
                )  # utf-8-sig：兼容带 BOM 的 UTF-8 文件；页码为 None（纯文本无页概念）
            except UnicodeDecodeError as error:  # 不是 UTF-8
                raise AppError(
                    "文本文件必须是UTF-8编码", 422
                ) from error  # 422 拒绝（不接受 GBK 等本地编码）
            if not document.page_content.strip():  # 去空白后为空
                raise AppError("文档没有正文", 422)  # 空文件拒绝入库
            return [
                {
                    "page": document.metadata["page"],
                    "text": document.page_content,
                    "parser": "utf8",
                }
            ], []  # 单页结构 + 无图片
        if suffix in {
            ".png",
            ".jpg",
            ".jpeg",
        }:  # 图片类：本地无 OCR 能力，一律交给 MinerU
            return await self.mineru.parse(
                filename, content, on_remote=on_remote
            )  # 无 remote（新任务），OCR 结果由 MinerU 返回
        if suffix != ".pdf":
            raise AppError(
                "只接受UTF-8文本、Markdown、PDF或需OCR的图片", 422
            )  # 只支持这四类，其余 422
        # Unified preflight runs before BOTH modes and before resuming remote work.
        options = options or {}
        prepared = await self.pdf.prepare(content)
        content, inspection = prepared["content"], prepared["report"]
        forced = options.get("ocr_mode", "auto")
        retry_pages = options.get("ocr_pages", [])
        if any(
            type(page) is not int or not 1 <= page <= inspection["page_count"]
            for page in retry_pages
        ):
            raise AppError("OCR重识别页码超出原文件范围", 422)
        jobs = dict((remote or {}).get("document_jobs", {}))
        if remote and not jobs:
            jobs["full"] = remote

        async def invoke(name, *, mode="auto", page_range=""):
            async def remember(handle):
                jobs[name] = handle
                if on_remote:
                    await on_remote(
                        {**handle, "document_jobs": dict(jobs), "active_job": name}
                    )

            try:
                # Existing test/custom adapters keep the original protocol when no options are needed.
                kwargs = (
                    {"ocr_mode": mode, "page_range": page_range}
                    if mode != "auto" or page_range
                    else {}
                )
                return parsed_document(
                    await self.mineru.parse(
                        filename, content, jobs.get(name), remember, **kwargs
                    )
                )
            except Exception as error:
                from diabetes_platform.infrastructure.documents.mineru import (
                    RemotePending,
                )

                if isinstance(error, RemotePending):
                    raise RemotePending(
                        {**error.remote, "document_jobs": dict(jobs)}
                    ) from None
                raise

        needs_ocr = any(
            row["classification"] in {"scan_candidate", "no_text_review"}
            or row.get("text_replacement_ratio", 0) > 0.01
            for row in inspection["pages"]
        )
        if (
            parser_mode == "structured"
            or needs_ocr
            or remote
            or forced != "auto"
            or retry_pages
        ):
            result = await invoke("full", mode=forced)
        else:
            # Blank pages remain accounted for, and are not automatically called scans.
            result = ParsedDocument(
                [
                    {
                        "page": row["page"],
                        "text": row["text"],
                        "blocks": row["native_blocks"],
                        "parser": "pymupdf_native",
                        "mapping": "physical_page",
                        "notice": "本地文字复核未恢复完整标题、表格及图文位置；发布前须核对版面",
                    }
                    for row in inspection["pages"]
                ],
                prepared.get("images", []),
            )
        for number in retry_pages:
            replacement = await invoke(
                f"ocr:{number}", mode="ocr", page_range=str(number)
            )
            if {page.get("page") for page in replacement.pages} != {number}:
                raise AppError("OCR重识别结果没有可靠原始页码，拒绝猜测替换", 502)
            result.pages = sorted(
                [page for page in result.pages if page.get("page") != number]
                + replacement.pages,
                key=lambda row: row.get("page") or 0,
            )
            result.images = [
                image for image in result.images if image.get("page") != number
            ] + replacement.images
            result.tables = [
                table for table in result.tables if table.get("page") != number
            ] + replacement.tables
            for artifact in replacement.artifacts:
                artifact = dict(artifact)
                artifact["name"] = f"ocr-page-{number}-" + artifact["name"]
                result.artifacts.append(artifact)
            result.provenance.setdefault("ocr_retries", []).append(
                {"page": number, "mode": "ocr"}
            )
        result.inspection = inspection
        if options.get("corrections"):
            result = apply_corrections(result, options["corrections"])
        result.provenance["quality"] = parse_quality(result, inspection["page_count"])
        result.provenance["native_table_candidates"] = [
            table
            for row in inspection["pages"]
            for table in row.get("table_candidates", [])
        ]
        return result
