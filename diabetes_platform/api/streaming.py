"""Bounded request-owned SSE: backpressure, heartbeat and disconnect cancellation."""

import asyncio
import json
from contextlib import suppress

from fastapi.responses import StreamingResponse


def answer_stream(request, operation):
    async def events():
        queue = asyncio.Queue(maxsize=32)

        async def emit(event, data):
            await queue.put((event, data))

        async def run():
            try:
                result = await operation(emit)
                await emit("final", result)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 插件/任务隔离边界，不向用户暴露外部异常内容
                await emit("reset", {"message": "本轮未完成，已清除草稿"})
                await emit(
                    "error",
                    {"message": "本轮处理未完成；个人会话可重新加载以核对保存状态"},
                )
            finally:
                with suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

        task = asyncio.create_task(run())
        try:
            yield 'event: ready\ndata: {"draft_notice":"生成中的文字尚未完成引用校验，以最终回答为准"}\n\n'
            while True:
                if await request.is_disconnected():
                    break
                try:
                    item = await asyncio.wait_for(queue.get(), 5)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                event, data = item
                yield (
                    f"event: {event}\ndata: "
                    + json.dumps(data, ensure_ascii=False, allow_nan=False)
                    + "\n\n"
                )
                if event in {"final", "error"}:
                    break
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
