# 第7阶段实现；对应讲解见 doc/07 阶段教程。
import asyncio
import hmac
import json
import time
from uuid import UUID

from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from diabetes_platform.api.admin_dependencies import admin, writable_admin
from diabetes_platform.api.dependencies import get_services
from diabetes_platform.api.identity_dependencies import COOKIE_NAME
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.runtime.service import TERMINAL
from diabetes_platform.schemas.runtime import RunRequest

router = APIRouter(prefix="/api/agent", tags=["任务与实时状态"])


@router.post("/runs", status_code=202)
async def create(body: RunRequest, user=Depends(writable_admin), services=Depends(get_services)):
    return await services.runs.create(user["id"], body.kind, body.request)


@router.get("/runs/{identifier}")
async def get(identifier: UUID, user=Depends(admin), services=Depends(get_services)):
    return await services.runs.get(user["id"], str(identifier))


@router.post("/runs/{identifier}/cancel")
async def cancel(identifier: UUID, user=Depends(writable_admin), services=Depends(get_services)):
    return await services.runs.cancel(user["id"], str(identifier))


async def still_authorized(services, token, owner):
    user = await asyncio.to_thread(services.store.principal, token)
    if user["id"] != owner or user["role"] != "admin":
        raise AppError("会话或分析权限已失效", 403)
    return user


@router.get("/runs/{identifier}/events")
async def events(identifier: UUID, request: Request, user=Depends(admin), services=Depends(get_services)):
    identifier = str(identifier)
    await services.runs.get(user["id"], identifier)
    token = request.cookies.get(COOKIE_NAME, "")

    async def stream():
        started = time.monotonic()
        previous = None
        heartbeat = started
        while time.monotonic() - started < 120:
            if await request.is_disconnected():
                return
            try:
                await still_authorized(services, token, user["id"])
                row = await services.runs.get(user["id"], identifier)
            except AppError:
                yield (
                    "event: error\ndata: "
                    + json.dumps({"message": "任务不可读或会话已失效"}, ensure_ascii=False)
                    + "\n\n"
                )
                return
            if row["updated_at"] != previous:
                yield "event: state\ndata: " + json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n\n"
                previous = row["updated_at"]
            if row["state"] in TERMINAL:
                return
            if time.monotonic() - heartbeat >= 10:
                yield ": keepalive\n\n"
                heartbeat = time.monotonic()
            await asyncio.sleep(0.5)
        yield (
            "event: pause\ndata: "
            + json.dumps(
                {"id": identifier, "message": "本次观察结束，任务未被重新提交，可继续查询状态"}, ensure_ascii=False
            )
            + "\n\n"
        )

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.websocket("/runs/{identifier}/ws")
async def websocket_run(websocket: WebSocket, identifier: UUID):
    services = websocket.app.state.services
    token = websocket.cookies.get(COOKIE_NAME, "")
    try:
        if websocket.headers.get("origin") not in services.settings.allowed_origins:
            raise AppError("不允许的来源", 403)
        user = await asyncio.to_thread(services.store.principal, token)
        await still_authorized(services, token, user["id"])
        await services.runs.get(user["id"], str(identifier))
    except AppError:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        auth = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        if (
            not isinstance(auth, dict)
            or not isinstance(auth.get("csrf"), str)
            or not hmac.compare_digest(auth["csrf"], user["csrf"])
        ):
            await websocket.close(code=1008)
            return
        started = time.monotonic()
        previous = None
        while time.monotonic() - started < 120:
            await still_authorized(services, token, user["id"])
            row = await services.runs.get(user["id"], str(identifier))
            if row["updated_at"] != previous:
                await websocket.send_json({"type": "state", "run": row})
                previous = row["updated_at"]
            if row["state"] in TERMINAL:
                await websocket.close(code=1000)
                return
            try:
                message = await asyncio.wait_for(websocket.receive_json(), timeout=0.5)
            except TimeoutError:
                continue
            if isinstance(message, dict) and message.get("action") == "cancel":
                await services.runs.cancel(user["id"], str(identifier))
            else:
                await websocket.send_json({"type": "info", "message": "只支持取消当前本人任务"})
        await websocket.close(code=1000)
    except (WebSocketDisconnect, TimeoutError):
        return
    except AppError:
        await websocket.close(code=1008)
