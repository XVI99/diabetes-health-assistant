# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""Bounded owner-scoped jobs; interrupted paid calls are never automatically replayed."""

import asyncio
import logging
import time
from uuid import uuid4

from diabetes_platform.core.errors import AppError
from diabetes_platform.core.request_context import request_id, run_id

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
logger = logging.getLogger(__name__)


class RunService:
    def __init__(self, store, data_agent, attribution_agent):
        self.store = store
        self.runners = {
            "query": data_agent.run_tracked,
            "attribution": attribution_agent.run_tracked,
        }
        self.tasks = {}
        self.semaphore = asyncio.Semaphore(4)
        self.closing = False
        self.creation_lock = asyncio.Lock()

    async def start(self):
        await self.store.start()
        # This tutorial runs one application process; Redis is state storage, not a worker queue.
        for row in await self.store.records():
            if row["state"] not in TERMINAL:
                row.update(
                    state="interrupted",
                    message="上次进程已退出，未自动重发模型调用",
                    updated_at=time.time(),
                )
                await self.store.put(row)

    def public(self, row):
        return {
            key: value
            for key, value in row.items()
            if key not in {"owner_id", "expires_at"}
        }

    async def get(self, owner, identifier):
        row = await self.store.get(identifier)
        if not row or row["owner_id"] != owner:
            raise AppError("任务不存在、已过期或无权读取", 404)
        return self.public(row)

    async def create(self, owner, kind, request):
        async with self.creation_lock:
            return await self._create(owner, kind, request)

    async def _create(self, owner, kind, request):
        if self.closing or len(self.tasks) >= 32:
            raise AppError("运行队列已满或正在关闭", 429)
        records = await self.store.records()
        if len(records) >= 128:
            old = sorted(
                (row for row in records if row["state"] in TERMINAL),
                key=lambda row: row["updated_at"],
            )
            if not old:
                raise AppError("运行状态容量已满", 429)
            for row in old[: len(records) - 127]:
                await self.store.delete(row["id"])
        row = {
            "id": str(uuid4()),
            "owner_id": owner,
            "kind": kind,
            "state": "queued",
            "created_at": time.time(),
            "updated_at": time.time(),
            "events": [],
            "result": None,
            "message": "排队等待",
            "request_id": request_id.get(),
        }
        await self.store.put(row)
        task = asyncio.create_task(self.execute(row, request))
        self.tasks[row["id"]] = task
        task.add_done_callback(lambda completed: self.finished(row["id"], completed))
        return self.public(row)

    def finished(self, identifier, task):
        self.tasks.pop(identifier, None)
        if not task.cancelled() and task.exception() is not None:
            logger.error("runtime_state_write_failed run=%s", identifier)

    async def execute(self, row, request):
        run_token = run_id.set(row["id"])
        request_token = request_id.set(row.get("request_id", "background"))
        try:
            async with self.semaphore:
                row.update(state="running", message="执行中", updated_at=time.time())
                await self.store.put(row)

                async def progress(event):
                    row["events"] = (row["events"] + [{"at": time.time(), **event}])[
                        -64:
                    ]
                    row["updated_at"] = time.time()
                    await self.store.put(row)

                result = await asyncio.wait_for(
                    self.runners[row["kind"]](request, progress), timeout=110
                )
                row.update(state="completed", result=result, message="执行完成")
        except asyncio.CancelledError:
            row.update(
                state="interrupted" if self.closing else "cancelled",
                message="等待已停止；远端请求可能仍在执行，未自动重发",
            )
        except Exception as error:
            row.update(
                state="failed",
                message=str(error)
                if isinstance(error, AppError)
                else "任务失败，请核对服务与输入；未返回内部凭据",
            )
        finally:
            row["updated_at"] = time.time()
            try:
                await self.store.put(row)
            finally:
                request_id.reset(request_token)
                run_id.reset(run_token)

    async def cancel(self, owner, identifier):
        row = await self.get(owner, identifier)
        task = self.tasks.get(identifier)
        if row["state"] not in TERMINAL and task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            current = await self.store.get(identifier)
            if current and current["state"] not in TERMINAL:
                current.update(
                    state="cancelled", message="已取消排队等待", updated_at=time.time()
                )
                await self.store.put(current)
        return await self.get(owner, identifier)

    async def close(self):
        self.closing = True
        identifiers = list(self.tasks)
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for identifier in identifiers:
            row = await self.store.get(identifier)
            if row and row["state"] not in TERMINAL:
                row.update(
                    state="interrupted",
                    message="应用退出，未自动重发",
                    updated_at=time.time(),
                )
                await self.store.put(row)
        await self.store.close()
