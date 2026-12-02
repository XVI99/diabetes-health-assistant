"""Bound model calls and waiting requests within one serving event loop.

Every gateway in the worker shares this budget, including HyDE and extraction.
This is deliberately not a distributed quota: N server workers have N budgets.
"""

import asyncio
from contextlib import asynccontextmanager

from diabetes_platform.core.errors import ModelOverloaded


class ModelCallBudget:
    def __init__(self, concurrency=4, max_waiting=16, wait_seconds=3.0):
        if type(concurrency) is not int or concurrency < 1:
            raise ValueError("concurrency must be a positive integer")
        if type(max_waiting) is not int or max_waiting < 0:
            raise ValueError("max_waiting must be a nonnegative integer")
        if not 0 < wait_seconds <= 60:
            raise ValueError("wait_seconds must be in (0, 60]")
        self.policy = (concurrency, max_waiting, float(wait_seconds))
        self._semaphore = asyncio.Semaphore(concurrency)
        self.active = self.waiting = 0
        self.peak_active = self.peak_waiting = 0
        self.admitted = self.rejected = self.timed_out = self.canceled_waits = 0

    def snapshot(self):
        return {
            "scope": "single_process_single_serving_event_loop",
            "concurrency": self.policy[0],
            "max_waiting": self.policy[1],
            "wait_seconds": self.policy[2],
            **{
                name: getattr(self, name)
                for name in (
                    "active",
                    "waiting",
                    "peak_active",
                    "peak_waiting",
                    "admitted",
                    "rejected",
                    "timed_out",
                    "canceled_waits",
                )
            },
        }

    @asynccontextmanager
    async def slot(self):
        # Before the first await, admission and queue accounting are atomic with
        # respect to other coroutines on this event loop. Semaphore keeps FIFO.
        if self._semaphore.locked():
            if self.waiting >= self.policy[1]:
                self.rejected += 1
                raise ModelOverloaded("模型请求繁忙，等待队列已满，请稍后重试", 429)
            self.waiting += 1
            self.peak_waiting = max(self.peak_waiting, self.waiting)
            try:
                await asyncio.wait_for(self._semaphore.acquire(), self.policy[2])
            except TimeoutError:
                self.timed_out += 1
                raise ModelOverloaded("等待模型处理超时，请稍后重试", 429) from None
            except asyncio.CancelledError:
                self.canceled_waits += 1
                raise
            finally:
                self.waiting -= 1
        else:
            await self._semaphore.acquire()
        self.active += 1
        self.admitted += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            yield self
        finally:
            self.active -= 1
            self._semaphore.release()


def shared_budget(settings):
    """A loop-owned registry avoids leaking closed test loops or splitting quotas
    between gateway instances. Conflicting policies fail rather than bypass limits.
    """
    loop = asyncio.get_running_loop()
    policy = (
        getattr(settings, "llm_max_concurrency", 4),
        getattr(settings, "llm_max_waiting", 16),
        float(getattr(settings, "llm_queue_timeout", 3.0)),
    )
    budget = getattr(loop, "_diabetes_model_call_budget", None)
    if budget is None:
        budget = ModelCallBudget(*policy)
        loop._diabetes_model_call_budget = budget
    elif budget.policy != policy:
        raise ValueError("一个服务事件循环只能配置一套模型调用容量限制")
    return budget
