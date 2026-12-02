"""Authenticated assistant endpoints; all mutations enforce same-origin and CSRF."""
# ruff: noqa: B008

from uuid import UUID

from fastapi import APIRouter, Depends, Request

from diabetes_platform.api.dependencies import get_services
from diabetes_platform.api.identity_dependencies import current_user, writable_user
from diabetes_platform.api.streaming import answer_stream
from diabetes_platform.schemas.assistant import (
    AssistantCancel,
    AssistantExecution,
    AssistantRequest,
    MemoryDelete,
    MemoryKind,
    MemoryProposal,
    MemoryWrite,
)

router = APIRouter(prefix="/api/me", tags=["健康助手与个人记忆"])


@router.get("/memories")
def memories(user=Depends(current_user), services=Depends(get_services)):
    return services.assistant_repo.profile(user["id"])


@router.post("/memories/propose")
def propose(
    body: MemoryProposal, user=Depends(writable_user), services=Depends(get_services)
):
    return services.memory.propose(body.text)


@router.post("/memories")
def remember(
    body: MemoryWrite, user=Depends(writable_user), services=Depends(get_services)
):
    return services.assistant_repo.write_memory(user["id"], body)


@router.delete("/memories/{kind}")
def forget(
    kind: MemoryKind,
    body: MemoryDelete,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    return services.assistant_repo.forget(user["id"], kind, body.expected_revision)


@router.post("/assistant/plan")
async def plan(
    body: AssistantRequest, user=Depends(writable_user), services=Depends(get_services)
):
    return await services.assistant.plan(user["id"], body)


@router.get("/assistant/tasks")
def tasks(user=Depends(current_user), services=Depends(get_services)):
    return {"items": services.assistant_repo.list_tasks(user["id"])}


@router.get("/assistant/tasks/{task_id}")
def task(task_id: UUID, user=Depends(current_user), services=Depends(get_services)):
    return services.assistant_repo.public(
        services.assistant_repo.task(user["id"], str(task_id))
    )


@router.post("/assistant/tasks/{task_id}/execute")
async def execute(
    task_id: UUID,
    body: AssistantExecution,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    return await services.assistant.execute(user["id"], str(task_id), body)


@router.post("/assistant/tasks/{task_id}/stream")
async def stream(
    task_id: UUID,
    body: AssistantExecution,
    request: Request,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    services.assistant_repo.task(user["id"], str(task_id))
    return answer_stream(
        request,
        lambda emit: services.assistant.execute(
            user["id"], str(task_id), body, callback=emit
        ),
    )


@router.post("/assistant/tasks/{task_id}/cancel")
def cancel(
    task_id: UUID,
    body: AssistantCancel,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    return services.assistant_repo.stop(
        user["id"], str(task_id), body.expected_revision
    )
