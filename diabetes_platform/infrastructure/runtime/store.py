# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""Optional Redis runtime state; no model credentials or full request bodies are stored."""

import copy
import json
import time
from functools import wraps

from diabetes_platform.core.errors import AppError


def backend_guard(function):
    @wraps(function)
    async def guarded(*args, **kwargs):
        try:
            return await function(*args, **kwargs)
        except AppError:
            raise
        except Exception as error:
            raise AppError("运行状态存储不可用或数据格式异常", 503) from error

    return guarded


class RunStore:
    def __init__(self, settings):
        self.memory = {}
        self.prefix = settings.runtime_prefix + ":"
        self.redis = None
        if settings.runtime_redis_url:
            from redis.asyncio import Redis

            self.redis = Redis.from_url(
                settings.runtime_redis_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1
            )

    @backend_guard
    async def records(self):
        if self.redis is not None:
            keys = []
            async for key in self.redis.scan_iter(match=self.prefix + "*", count=100):
                keys.append(key)
                if len(keys) > 512:
                    raise AppError("运行状态命名空间超过学习上限，请核对专用前缀", 503)
            values = await self.redis.mget(keys) if keys else []
            return [json.loads(value) for value in values if value]
        now = time.time()
        self.memory = {key: row for key, row in self.memory.items() if row["expires_at"] > now}
        return copy.deepcopy(list(self.memory.values()))

    @backend_guard
    async def get(self, identifier):
        if self.redis is not None:
            value = await self.redis.get(self.prefix + identifier)
            return json.loads(value) if value else None
        row = self.memory.get(identifier)
        return copy.deepcopy(row) if row and row["expires_at"] > time.time() else None

    @backend_guard
    async def put(self, row):
        saved = {**row, "expires_at": time.time() + 900}
        if self.redis is not None:
            await self.redis.set(
                self.prefix + row["id"], json.dumps(saved, ensure_ascii=False, allow_nan=False), ex=900
            )
        else:
            self.memory[row["id"]] = copy.deepcopy(saved)

    @backend_guard
    async def delete(self, identifier):
        if self.redis is not None:
            await self.redis.delete(self.prefix + identifier)
        else:
            self.memory.pop(identifier, None)

    @backend_guard
    async def start(self):
        if self.redis is not None:
            await self.redis.ping()

    async def close(self):
        if self.redis is not None:
            await self.redis.aclose()
