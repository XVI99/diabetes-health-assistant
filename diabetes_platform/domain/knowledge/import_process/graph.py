"""九个导入节点：每步落记录和中间产物，草稿与发布分离。"""

import asyncio
import hashlib
import json
from datetime import date

import httpx
from langgraph.graph import END, START, StateGraph

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.knowledge.chunking import chunk_pages
from diabetes_platform.domain.knowledge.import_process.enrichment import (
    enrich_topics,
    inspect_local_image_references,
    process_images,
)
from diabetes_platform.domain.knowledge.import_process.state import (
    NODE_LABELS,
    ImportState,
)
from diabetes_platform.infrastructure.documents.contracts import (
    PDFCheckError,
    parsed_document,
)
from diabetes_platform.infrastructure.observability import NO_OBSERVABILITY


class ImportWorkflow:
    def __init__(
        self, repository, parser, blobs, vectors, embedder, pending_error, vision=None
    ):
        self.repository, self.parser, self.blobs = repository, parser, blobs
        self.observer = NO_OBSERVABILITY
        self.vectors, self.embedder = vectors, embedder
        self.pending_error, self.vision = pending_error, vision
        graph = StateGraph(ImportState)
        previous = START
        for node in NODE_LABELS:
            # 闭包的默认参数固定当前节点，避免循环结束后所有回调都变成persist。
            async def execute(state, node_name=node):
                return await self.run_node(node_name, state)

            graph.add_node(node, execute)
            graph.add_edge(previous, node)
            previous = node
        graph.add_edge(previous, END)
        self.graph = graph.compile()

    async def run_node(self, node, state):
        with self.observer.span("ingestion." + node):
            return await self._run_node(node, state)

    async def _run_node(self, node, state):
        await asyncio.to_thread(self.repository.assert_delivery, task_id=state["task_id"])
        task = await asyncio.to_thread(self.repository.task, state["task_id"])
        if task["status"] == "canceled":
            raise asyncio.CancelledError
        record = await asyncio.to_thread(
            self.repository.node_start, state["task_id"], node, NODE_LABELS[node]
        )
        try:
            update, snapshot, summary, warnings = await getattr(self, node)(state)
            raw = json.dumps(
                snapshot, ensure_ascii=False, allow_nan=False, indent=2
            ).encode("utf-8")
            if len(raw) > 8 * 1024 * 1024:
                raise AppError("单节点中间产物超过8MiB，请拆分资料后重新导入", 413)
            await asyncio.to_thread(self.repository.assert_delivery, task_id=state["task_id"])
            key = await self.blobs.put(raw, "application/json")
            artifact = {
                "name": node + ".json",
                "key": key,
                "media_type": "application/json",
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "url": f"/api/knowledge/admin/tasks/{state['task_id']}/artifacts/{key}",
            }
            await asyncio.to_thread(
                self.repository.node_finish,
                record,
                "completed",
                summary,
                warnings,
                [artifact] + update.pop("_artifacts", []),
            )
            update["warnings"] = list(
                dict.fromkeys(state.get("warnings", []) + warnings)
            )
            return update
        except self.pending_error:
            await asyncio.to_thread(
                self.repository.node_finish,
                record,
                "waiting",
                error="远端解析未完成，继续时复用句柄",
            )
            raise
        except asyncio.CancelledError:
            task = await asyncio.to_thread(self.repository.task, state["task_id"])
            await asyncio.shield(
                asyncio.to_thread(
                    self.repository.node_finish,
                    record,
                    "canceled" if task["status"] == "canceled" else "interrupted",
                    error="进程关闭，需显式继续",
                )
            )
            raise
        except Exception as error:
            if isinstance(error, PDFCheckError) and error.details:
                raw = json.dumps(
                    error.details, ensure_ascii=False, allow_nan=False
                ).encode()
                key = await self.blobs.put(raw, "application/json")
                await asyncio.to_thread(
                    self.repository.node_finish,
                    record,
                    "failed",
                    error=str(error),
                    artifacts=[
                        {
                            "name": "pdf-preflight-failure.json",
                            "key": key,
                            "media_type": "application/json",
                            "size": len(raw),
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "url": f"/api/knowledge/admin/tasks/{state['task_id']}/artifacts/{key}",
                        }
                    ],
                )
                raise
            if node == "parse" and (
                isinstance(error, httpx.TransportError)
                or (
                    isinstance(error, httpx.HTTPStatusError)
                    and error.response.status_code in {429, 500, 502, 503, 504}
                )
            ):
                task = await asyncio.to_thread(self.repository.task, state["task_id"])
                if task.get("remote"):
                    await asyncio.to_thread(
                        self.repository.node_finish,
                        record,
                        "waiting",
                        error="远端通信中断，保留已有句柄",
                    )
                    raise
            message = (
                str(error)
                if isinstance(error, (AppError, ValueError))
                else "本节点处理失败，请检查输入或服务配置"
            )
            await asyncio.to_thread(
                self.repository.node_finish, record, "failed", error=message
            )
            raise

    async def validate(self, state):
        request = state["request"]
        if request["strategy"] not in {
            "structured",
            "small_to_big",
            "sliding",
            "semantic",
        }:
            raise AppError("未知切片策略", 422)
        if request.get("parser_mode", "structured") not in {"auto", "structured"}:
            raise AppError("未知解析模式", 422)
        filename = request["filename"].lower()
        if not filename.endswith(
            (".md", ".txt", ".pdf", ".zip", ".png", ".jpg", ".jpeg")
        ):
            raise AppError("不支持的文件格式", 422)
        if request.get("issued_at"):
            try:
                parsed_date = date.fromisoformat(request["issued_at"])
                if parsed_date.isoformat() != request["issued_at"]:
                    raise ValueError
            except ValueError as error:
                raise AppError("发布日期须为YYYY-MM-DD", 422) from error
        metadata = {
            key: request.get(key, "")
            for key in ("source_org", "issued_at", "audience", "parser_mode")
        }
        snapshot = {
            "filename": request["filename"],
            "title": request["title"],
            "version_id": state["version_id"],
            "metadata": metadata,
            "strategy": request["strategy"],
        }
        return {}, snapshot, snapshot, []

    async def parse(self, state):
        request = state["request"]

        async def remember(handle):
            await asyncio.to_thread(
                self.repository.update_task, state["task_id"], remote=handle
            )

        content = await self.blobs.get(request["blob"])
        options = request.get("parse_options", {})
        extra = (
            {"options": options}
            if options.get("ocr_pages")
            or options.get("corrections")
            or options.get("ocr_mode", "auto") != "auto"
            else {}
        )
        result = parsed_document(
            await self.parser.parse(
                request["filename"],
                content,
                state.get("remote"),
                remember,
                parser_mode=request.get("parser_mode", "structured"),
                **extra,
            )
        )
        pages, images = result
        if not pages or not any(page["text"].strip() for page in pages):
            raise AppError("解析后没有有效正文", 422)
        if sum(len(page["text"]) for page in pages) > 300000:
            raise AppError("解析正文超过30万字符", 413)
        image_manifest = [
            {key: image.get(key) for key in ("page", "name", "path")}
            for image in images
        ]
        warnings = [
            page["notice"] for page in pages if page.get("notice")
        ] + result.warnings
        artifacts = []
        for item in result.artifacts:
            raw = item["content"]
            if len(raw) > 8 * 1024 * 1024:
                raise AppError("解析原始产物超出归档上限", 413)
            key = await self.blobs.put(raw, item["media_type"])
            artifacts.append(
                {
                    "name": item["name"],
                    "key": key,
                    "media_type": item["media_type"],
                    "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "url": f"/api/knowledge/admin/tasks/{state['task_id']}/artifacts/{key}",
                }
            )
        pdf = {
            "inspection": result.inspection,
            "tables": result.tables,
            "provenance": result.provenance,
            "artifacts": artifacts,
        }
        return (
            {"pages": pages, "images": images, "pdf": pdf, "_artifacts": artifacts},
            {"pages": pages, "images": image_manifest, "pdf": pdf},
            {
                "pages": result.inspection.get("page_count", len(pages)),
                "images": len(images),
                "tables": len(result.tables),
                "mapped_pages": sum(page.get("page") is not None for page in pages),
                "parsers": sorted({p.get("parser", "unknown") for p in pages}),
            },
            warnings,
        )

    async def images(self, state):
        pages, images, warnings = await process_images(
            state["pages"],
            state["images"],
            state["version_id"],
            self.blobs,
            self.vision,
        )
        original = {
            "kind": "original",
            "key": state["request"].get("original_blob", state["request"]["blob"]),
            "name": state["request"]["filename"],
        }
        assets = [original] + images
        return (
            {"pages": pages, "assets": assets},
            {"pages": pages, "assets": assets},
            {
                "images": len(images),
                "captions": sum(
                    image["caption_status"] == "generated" for image in images
                ),
            },
            warnings,
        )

    async def chunk(self, state):
        request = state["request"]
        chunks = await chunk_pages(
            state["pages"],
            state["version_id"],
            request["title"],
            request["source_url"] or "/api/knowledge/versions/" + state["version_id"],
            request["strategy"],
            self.embedder,
        )
        if not chunks:
            raise AppError("解析后没有有效切片", 422)
        return (
            {"chunks": chunks},
            {"chunks": chunks},
            {
                "chunks": len(chunks),
                "sections": len({c["section_id"] for c in chunks}),
                "max_characters": max(len(c["text"]) for c in chunks),
            },
            [],
        )

    async def topics(self, state):
        # 不原地修改LangGraph上一节点状态；复制切片后进行富化。
        chunks = [dict(chunk) for chunk in state["chunks"]]
        topics = enrich_topics(chunks, state["request"]["category"])
        return (
            {"chunks": chunks, "topics": topics},
            {"topics": topics, "chunks": chunks},
            {
                "method": topics["method"],
                "topics": topics["topics"],
                "terms": len(topics["terms"]),
            },
            [],
        )

    async def embed(self, state):
        prepared = await self.vectors.embed_chunks(state["chunks"])
        mode = (
            "lexical"
            if not self.embedder.enabled
            else (
                "bge_m3_hybrid" if getattr(self.embedder, "hybrid", False) else "dense"
            )
        )
        info = {
            "mode": mode,
            "expected": len(state["chunks"]),
            "embedded": len(prepared),
            "model": self.embedder.identity if self.embedder.enabled else "none",
            "dimension": len(prepared[0]["dense"]) if prepared else 0,
        }
        warnings = (
            ["未配置真实Embedding，本版本使用词法检索；没有生成语义向量"]
            if mode == "lexical"
            else []
        )
        return {"prepared": prepared}, info, info, warnings

    async def index(self, state):
        # 续跑若产生不同数量的切片，先清理同一未发布版本的旧点，其他版本不受影响。
        await asyncio.to_thread(self.repository.assert_delivery, version_id=state["version_id"])
        await self.vectors.delete_version(state["version_id"])
        await asyncio.to_thread(self.repository.assert_delivery, version_id=state["version_id"])
        info = await self.vectors.write(state["chunks"], state["prepared"])
        await asyncio.to_thread(self.repository.assert_delivery, version_id=state["version_id"])
        return {"index": info}, info, info, []

    async def quality(self, state):
        blockers, warnings = [], []
        pdf_quality = state.get("pdf", {}).get("provenance", {}).get("quality", {})
        blockers.extend(pdf_quality.get("blockers", []))
        warnings.extend(pdf_quality.get("warnings", []))
        chunks, assets = state["chunks"], state["assets"]
        ids = {chunk["id"] for chunk in chunks}
        keys = {asset["key"] for asset in assets if asset["kind"] == "image"}
        if len(ids) != len(chunks) or any(
            chunk["version"] != state["version_id"] for chunk in chunks
        ):
            blockers.append("切片ID重复或所属版本错误")
        if len([asset for asset in assets if asset["kind"] == "image"]) != len(
            state["images"]
        ):
            blockers.append("有图片保存失败或缺少有效字节")
        blockers.extend(
            warning
            for warning in state.get("warnings", [])
            if any(
                marker in warning
                for marker in (
                    "缺少有效字节",
                    "保存失败",
                    "多个同名候选",
                    "没有随文提供",
                    "未定义的图片引用",
                )
            )
        )
        for page in state["pages"]:
            # 图片节点会规范化Markdown引用；保留下来的本地路径说明未能关联原图。
            for target in inspect_local_image_references(page["text"]):
                if target.startswith("/api/knowledge/versions/"):
                    if target.rsplit("/", 1)[-1] not in keys:
                        blockers.append("受控图片地址没有对应原图")
                else:
                    blockers.append("存在未解决的本地图片引用：" + target[:120])
        for chunk in chunks:
            if not chunk["text"].strip() or not set(chunk.get("asset_ids", [])) <= keys:
                blockers.append("存在空切片或无法关联的切片图片")
            if any(
                term["evidence"] not in chunk["text"] for term in chunk.get("terms", [])
            ):
                blockers.append("术语标注没有对应原文证据")
        indexed_count = (
            state["index"].get("lexical_chunks", 0)
            if state["index"]["mode"] == "lexical"
            else state["index"]["indexed"]
        )
        if indexed_count != len(chunks) or state["index"]["expected"] != len(chunks):
            blockers.append("索引数量与应处理切片数不一致")
        for key, label in (
            ("source_org", "来源机构"),
            ("issued_at", "发布日期"),
            ("audience", "适用人群"),
        ):
            if not state["request"].get(key):
                warnings.append(label + "未填写，请审核时核对原件，不能自动猜测")
        if not state["topics"]["topics"]:
            warnings.append("词表未识别出健康主题，请核对资料适用范围")
        quality = {
            "blockers": list(dict.fromkeys(blockers)),
            "warnings": list(dict.fromkeys(state.get("warnings", []) + warnings)),
            "chunk_count": len(chunks),
            "image_count": len(keys),
        }
        return {"quality": quality}, quality, quality, warnings

    async def persist(self, state):
        request = state["request"]
        report = {
            "schema_version": 1,
            "task_id": state["task_id"],
            "metadata": {
                key: request.get(key, "")
                for key in ("source_org", "issued_at", "audience", "parser_mode")
            },
            "topics": state["topics"],
            "index": state["index"],
            "quality": state["quality"],
            "review": None,
            "pdf": state.get("pdf", {}),
            "reprocess": {
                "source_task": request.get("reprocess_of"),
                "note": request.get("correction_note", ""),
                "actor_id": request.get("corrected_by"),
                "options": request.get("parse_options", {}),
            },
        }
        content = await self.blobs.get(request["blob"])
        await asyncio.to_thread(
            self.repository.create_version,
            request["title"],
            request["source_url"] or "/api/knowledge/versions/" + state["version_id"],
            "review_required_upload",
            request.get("source_sha256") or hashlib.sha256(content).hexdigest(),
            state["pages"],
            state["chunks"],
            state["assets"],
            state["version_id"],
            request["category"],
            report,
        )
        receipt = {
            "version_id": state["version_id"],
            "status": "draft",
            "automatic_publication": False,
            "publishable_after_review": not bool(state["quality"]["blockers"]),
        }
        return {"report": report}, receipt, receipt, []
