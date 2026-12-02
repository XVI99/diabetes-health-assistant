# 第3阶段实现；对应讲解见 doc/03 阶段教程。
import asyncio
import hashlib
import json
import logging
from functools import wraps
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.knowledge.chunking import chunk_pages
from diabetes_platform.domain.knowledge.import_process.graph import ImportWorkflow
from diabetes_platform.infrastructure.database.ingestion_delivery import (
    DeliveryLeaseLost,
)
from diabetes_platform.infrastructure.documents.contracts import PDFCheckError
from diabetes_platform.infrastructure.observability import (
    NO_OBSERVABILITY,
    annotate,
    traced,
)

logger = logging.getLogger(__name__)


def serialized_submission(function):
    @wraps(function)
    async def wrapped(self, *args, **kwargs):
        async with self.submission_lock:
            return await function(self, *args, **kwargs)

    return wrapped


class IngestionService:
    def __init__(
        self,
        repository,
        parser,
        blobs,
        vectors,
        embedder,
        pending_error,
        vision=None,
        *,
        settings=None,
        observer=None,
        publisher=None,
        worker_mode=False,
    ):
        self.repository, self.parser, self.blobs = repository, parser, blobs
        self.vectors, self.embedder, self.pending_error = (
            vectors,
            embedder,
            pending_error,
        )
        self.backend = getattr(settings, "ingestion_backend", "local")
        self.worker_mode = worker_mode
        self.observer = observer or NO_OBSERVABILITY
        self.dispatch_interval = getattr(settings, "ingestion_dispatch_interval", 15)
        self.publisher = publisher
        if self.backend == "celery" and self.publisher is None and not worker_mode:
            from diabetes_platform.infrastructure.tasks.celery_app import (
                CeleryPublisher,
            )

            self.publisher = CeleryPublisher(settings)
        self.queue = asyncio.Queue(maxsize=32)
        self.workers = []
        self.active = {}
        self.submission_lock = asyncio.Lock()
        self.workflow = ImportWorkflow(
            repository, parser, blobs, vectors, embedder, pending_error, vision
        )
        self.workflow.observer = self.observer

    async def start(self):
        if self.worker_mode:
            raise RuntimeError("独立Worker只能执行已认领任务，不能启动Web投递器")
        if self.backend == "celery":
            await asyncio.to_thread(self.repository.initialize_outbox)
            self.workers = [asyncio.create_task(self.dispatch_loop())]
        else:
            await asyncio.to_thread(self.repository.mark_interrupted)
            self.workers = [asyncio.create_task(self.work()) for _ in range(2)]

    async def seed_guides(self, guides):
        for guide in guides:
            if self.repository.has_title(guide["title"]):
                continue
            version_id = str(uuid5(NAMESPACE_URL, "bundled:" + guide["id"]))
            pages = [{"page": None, "text": guide["text"]}]
            chunks = await chunk_pages(pages, version_id, guide["title"], guide["url"])
            self.repository.create_version(
                guide["title"],
                guide["url"],
                "bundled_learning_summary",
                hashlib.sha256(guide["text"].encode()).hexdigest(),
                pages,
                chunks,
                [],
                version_id,
            )
            self.repository.publish(version_id, "bundled-learning-not-clinical-review")

    @serialized_submission
    async def submit(
        self,
        owner_id,
        title,
        filename,
        content,
        source_url,
        strategy,
        category="health_education",
        parser_mode="structured",
        source_org="",
        issued_at="",
        audience="",
        *,
        parse_options=None,
        pdf_password=None,
        reuse_existing=False,
        reprocess_of=None,
        correction_note="",
        original_reference=None,
    ):
        if not content or len(content) > 8 * 1024 * 1024:
            raise AppError("文件须非空且不超过8MiB", 413)
        if (parse_options or {}).get("corrections") and not reprocess_of:
            raise AppError("人工修正须基于已有解析版本提交", 422)
        if self.backend == "local" and self.queue.full():
            raise AppError("导入队列已满，请稍后重试", 429)
        original_content = content
        source_sha256 = (original_reference or {}).get("sha256") or hashlib.sha256(
            content
        ).hexdigest()
        signature = hashlib.sha256(
            json.dumps(
                {
                    "sha256": source_sha256,
                    "title": title,
                    "source_url": source_url,
                    "source_org": source_org,
                    "issued_at": issued_at,
                    "audience": audience,
                    "strategy": strategy,
                    "category": category,
                    "mode": parser_mode,
                    "options": parse_options or {},
                    "adapter": "pdf-import-v2",
                    "tier": getattr(getattr(self.parser, "mineru", None), "tier", ""),
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        if reuse_existing:
            duplicate = await asyncio.to_thread(
                self.repository.recent_duplicate, signature
            )
            if duplicate:
                return {
                    "id": duplicate["id"],
                    "status": duplicate["status"],
                    "version_id": duplicate["version_id"],
                    "reused": True,
                }
        if pdf_password:
            if not filename.lower().endswith(".pdf"):
                raise AppError("打开密码仅适用于PDF", 422)
            prepared = await self.parser.pdf.prepare(content, pdf_password)
            content = prepared["content"]
            if len(content) > 8 * 1024 * 1024:
                raise AppError("解锁后的PDF超过8MiB，请拆分资料", 413)
        original_key = (original_reference or {}).get("key") or await self.blobs.put(
            original_content
        )
        key = (
            original_key
            if content == original_content and not original_reference
            else await self.blobs.put(content, "application/pdf")
        )
        request = {
            "title": title,
            "filename": filename.replace("\\", "/").split("/")[-1],
            "blob": key,
            "source_url": source_url,
            "strategy": strategy,
            "category": category,
            "parser_mode": parser_mode,
            "source_org": source_org,
            "issued_at": issued_at,
            "audience": audience,
            "version_id": str(uuid4()),
            "original_blob": original_key,
            "source_sha256": source_sha256,
            "parse_signature": signature,
            "parse_options": parse_options or {},
            "reprocess_of": reprocess_of,
            "correction_note": correction_note,
            "corrected_by": owner_id if reprocess_of else None,
        }
        task_id = await asyncio.to_thread(
            self.repository.create_task, owner_id, request
        )
        try:
            if self.backend == "celery":
                await self.dispatch_one(task_id)
            else:
                self.queue.put_nowait(task_id)
        except asyncio.QueueFull as error:
            await asyncio.to_thread(
                self.repository.update_task,
                task_id,
                status="failed",
                error="queue_full",
            )
            raise AppError("导入队列已满", 429) from error
        return {"id": task_id, "status": "queued"}

    async def resume(self, task_id, remote=None, pdf_password=None):
        task = await asyncio.to_thread(self.repository.task, task_id)
        if task["status"] not in {"waiting_remote", "interrupted", "waiting_password"}:
            raise AppError("此状态不能继续，禁止重复提交同一运行任务", 409)
        handle = remote if remote is not None else task["remote"]
        if task["status"] == "waiting_password":
            if not pdf_password:
                raise AppError("请提供PDF打开密码后继续", 422)
            request = dict(task["request"])
            original = await self.blobs.get(
                request.get("original_blob", request["blob"])
            )
            prepared = await self.parser.pdf.prepare(original, pdf_password)
            if len(prepared["content"]) > 8 * 1024 * 1024:
                raise AppError("解锁后的PDF超过处理上限", 413)
            request["blob"] = await self.blobs.put(
                prepared["content"], "application/pdf"
            )
            request["password_removed_for_processing"] = True
            await asyncio.to_thread(
                self.repository.update_task, task_id, request=request
            )
        if handle is not None and handle.get("submission_state") == "unknown":
            raise AppError("先核对远端提交结果，不能自动重发", 409)
        if remote is not None:
            replacement = {
                key: self.parser.mineru.same_origin_url(remote[key])
                for key in ("status_url", "result_url")
            }
            jobs = dict((task.get("remote") or {}).get("document_jobs", {}))
            if jobs:
                name = (task.get("remote") or {}).get("active_job", "full")
                jobs[name] = replacement
                handle = {**replacement, "document_jobs": jobs, "active_job": name}
            else:
                handle = replacement  # Preserve legacy single-task adapter contract.
        if self.backend == "local" and self.queue.full():
            raise AppError("导入队列已满", 429)
        await asyncio.to_thread(self.repository.claim_resume, task_id, handle)
        try:
            if self.backend == "celery":
                await self.dispatch_one(task_id)
            else:
                self.queue.put_nowait(task_id)
        except asyncio.QueueFull as error:
            await asyncio.to_thread(
                self.repository.update_task, task_id, status=task["status"]
            )
            raise AppError("导入队列已满", 429) from error
        return {"id": task_id, "status": "queued"}

    async def cancel(self, task_id):
        task = await asyncio.to_thread(self.repository.task, task_id)
        if task["status"] in {"completed", "failed"}:
            raise AppError("已结束任务不能取消；需要重新处理时创建新版本", 409)
        if task["status"] != "canceled" and not await asyncio.to_thread(
            self.repository.cancel_task, task_id
        ):
            raise AppError("任务状态已变化，请刷新后操作", 409)
        running = self.active.get(task_id)
        if running:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        confirmation = {"confirmed": True, "scope": "local_only"}
        remote = task.get("remote")
        if remote:
            jobs = remote.get("document_jobs") or {"full": remote}
            results = {}
            for name, handle in jobs.items():
                try:
                    results[name] = await self.parser.mineru.cancel(handle)
                except (httpx.HTTPError, AppError):
                    results[name] = {
                        "confirmed": False,
                        "reason": "远端取消未确认，须核对服务端",
                    }
            confirmation = {
                "confirmed": all(r.get("confirmed") for r in results.values()),
                "jobs": results,
            }
        version_id = task["request"].get("version_id")
        if version_id:
            await self.vectors.delete_version(version_id)
        return {
            "id": task_id,
            "status": "canceled",
            "remote_cancellation": confirmation,
        }

    async def reprocess(self, owner_id, task_id, options, note):
        task = await asyncio.to_thread(self.repository.task, task_id)
        if task["status"] not in {"completed", "failed", "canceled"}:
            raise AppError("先等待或取消当前任务，再重新处理", 409)
        request = task["request"]
        if options.get("corrections"):
            if not task.get("version_id"):
                raise AppError("此任务没有已保存内容块，不能直接人工修正", 422)
            version = await asyncio.to_thread(
                self.repository.version, task["version_id"]
            )
            blocks = {
                block["id"]: block
                for page in version["pages"]
                for block in page.get("blocks", [])
            }
            options = {
                **options,
                "corrections": [dict(c) for c in options["corrections"]],
            }
            for correction in options["corrections"]:
                block = blocks.get(correction["block_id"])
                if block is None:
                    raise AppError("原版本不存在该内容块", 422)
                correction["expected_sha256"] = hashlib.sha256(
                    block["text"].encode()
                ).hexdigest()
        content = await self.blobs.get(request["blob"])
        return await self.submit(
            owner_id,
            request["title"],
            request["filename"],
            content,
            request["source_url"],
            request["strategy"],
            request.get("category", "health_education"),
            request.get("parser_mode", "structured")
            if options.get("corrections")
            else "structured",
            request.get("source_org", ""),
            request.get("issued_at", ""),
            request.get("audience", ""),
            parse_options=options,
            reprocess_of=task_id,
            correction_note=note,
            original_reference={
                "key": request.get("original_blob", request["blob"]),
                "sha256": request.get("source_sha256"),
            },
        )

    async def dispatch_one(self, task_id):
        if not await asyncio.to_thread(self.repository.reserve_delivery, task_id):
            return
        try:
            await asyncio.to_thread(self.publisher.publish, task_id)
        except Exception:  # noqa: BLE001 - Broker boundary; never log credentials.
            # DB outbox remains queued. Retry after the reserved interval;
            # a broker timeout may mean the first message was already delivered.
            logger.warning("Document delivery pending; broker publish not confirmed")

    async def dispatch_once(self):
        await asyncio.to_thread(self.repository.recover_expired_deliveries)
        for task_id in await asyncio.to_thread(self.repository.delivery_candidates):
            await self.dispatch_one(task_id)

    async def dispatch_loop(self):
        while True:
            try:
                await self.dispatch_once()
            except Exception:  # noqa: BLE001 - Persistent dispatcher must survive outages.
                logger.warning("Document dispatcher temporarily unavailable")
            await asyncio.sleep(self.dispatch_interval)

    async def watch_cancellation(self, task_id, running):
        while not running.done():
            await asyncio.sleep(0.5)
            task = await asyncio.to_thread(self.repository.task, task_id)
            if task["status"] == "canceled":
                running.cancel()
                return

    async def work(self):
        while True:
            task_id = await self.queue.get()
            try:
                await self.execute(task_id)
            finally:
                self.queue.task_done()

    async def delivery_owned(self):
        try:
            await asyncio.to_thread(self.repository.assert_delivery)
            return True
        except DeliveryLeaseLost:
            return False

    async def cleanup_version(self, version_id):
        # A stale owner must never intentionally delete the successor's same-version index.
        # Remote IO itself is not atomic with this SQLite check; no exactly-once claim.
        await asyncio.to_thread(self.repository.assert_delivery, version_id=version_id)
        await self.vectors.delete_version(version_id)
        await asyncio.to_thread(self.repository.assert_delivery, version_id=version_id)

    @traced("ingestion.execute")
    async def execute(self, task_id, *, claimed=False):
        version_id = None
        try:
            await asyncio.to_thread(self.repository.assert_delivery, task_id=task_id)
            task = await asyncio.to_thread(self.repository.task, task_id)
            if not claimed and not await asyncio.to_thread(
                self.repository.start_queued, task_id
            ):
                return
            request = task["request"]
            version_id = request.get("version_id") or str(uuid4())
            if "version_id" not in request:
                request["version_id"] = version_id
                await asyncio.to_thread(
                    self.repository.update_task, task_id, request=request
                )
            running = asyncio.create_task(
                self.workflow.graph.ainvoke(
                    {
                        "task_id": task_id,
                        "version_id": version_id,
                        "request": request,
                        "remote": task["remote"],
                        "warnings": [],
                    }
                )
            )
            self.active[task_id] = running
            watcher = asyncio.create_task(self.watch_cancellation(task_id, running))
            try:
                await running
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            completed = await asyncio.to_thread(
                self.repository.finish_running,
                task_id,
                status="completed",
                version_id=version_id,
                remote=None,
            )
            if not completed and version_id:
                await self.cleanup_version(version_id)
        except DeliveryLeaseLost:
            logger.warning("Document execution ownership changed; stale worker stopped")
            return
        except self.pending_error as error:
            if not await self.delivery_owned():
                return
            await asyncio.to_thread(
                self.repository.update_task,
                task_id,
                status="waiting_remote",
                remote=error.remote,
                error=str(error),
            )
        except asyncio.CancelledError:
            if not await self.delivery_owned():
                raise
            latest = await asyncio.to_thread(self.repository.task, task_id)
            if latest["status"] == "canceled":
                if version_id:
                    await self.cleanup_version(version_id)
                return
            await asyncio.to_thread(
                self.repository.update_task,
                task_id,
                status="interrupted",
                error="应用关闭，未自动重复提交远端任务",
            )
            raise
        except Exception as error:  # noqa: BLE001 - Worker boundary persists sanitized failures.
            if not await self.delivery_owned():
                return
            latest = await asyncio.to_thread(self.repository.task, task_id)
            if latest["status"] == "canceled":
                if version_id:
                    await self.cleanup_version(version_id)
                return
            if isinstance(error, PDFCheckError) and error.code in {
                "password_required",
                "password_invalid",
            }:
                await asyncio.to_thread(
                    self.repository.update_task,
                    task_id,
                    status="waiting_password",
                    error=str(error),
                )
                return
            # 远端句柄已保存，传输异常不能把任务封死为不可继续的failed。
            # submission_state=unknown仍要求人工核对并补句柄，绝不自动重发。
            recoverable_remote = isinstance(error, httpx.TransportError) or (
                isinstance(error, httpx.HTTPStatusError)
                and error.response.status_code in {429, 500, 502, 503, 504}
            )
            latest = await asyncio.to_thread(self.repository.task, task_id)
            if recoverable_remote and latest.get("remote"):
                await asyncio.to_thread(
                    self.repository.update_task,
                    task_id,
                    status="waiting_remote",
                    error="远端通信中断，请核对已有句柄后继续，禁止直接重复提交",
                )
                return
            cleanup_pending = False
            if version_id:
                try:
                    await self.cleanup_version(version_id)
                except DeliveryLeaseLost:
                    return
                except Exception:  # noqa: BLE001 - Cleanup failure cannot publish a draft.
                    # 即使清理暂时失败，未发布版本也不允许成为回答证据。
                    cleanup_pending = True
            message = (
                str(error)
                if isinstance(error, AppError)
                else "导入失败：文件、索引或协议不符合要求"
            )
            if cleanup_pending:
                message += "；本版本残留索引清理待重试，尚未发布"
            await asyncio.to_thread(
                self.repository.update_task, task_id, status="failed", error=message
            )
        finally:
            self.active.pop(task_id, None)
            try:
                latest = await asyncio.to_thread(self.repository.task, task_id)
                annotate(status=latest["status"], backend=self.backend)
            except Exception:  # noqa: BLE001 - Do not mask an original worker error.
                logger.warning("Document final status temporarily unavailable")

    async def close(self):
        for worker in self.workers:
            worker.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        if self.publisher is not None:
            await asyncio.to_thread(self.publisher.close)
