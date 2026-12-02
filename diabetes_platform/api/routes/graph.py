# 第6阶段实现；对应讲解见 doc/06 阶段教程。
import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends

from diabetes_platform.api.dependencies import get_services
from diabetes_platform.api.admin_dependencies import admin, writable_admin
from diabetes_platform.schemas.graph import ExtractGraphRequest, GraphCandidate, GraphSearch

router = APIRouter(prefix="/api/graph", tags=["有证据的知识图谱"])


@router.get("/status")
def status(services=Depends(get_services)):
    return {
        "enabled_by_configuration": services.graph_adapter.enabled,
        "graph_rag_enabled": services.settings.graph_rag_enabled,
        "notice": "配置状态不等于医学质量或持续在线保证。",
    }


@router.post("/search")
async def search(body: GraphSearch, services=Depends(get_services)):
    sources = await services.graph.sources(body.question)
    return {"items": sources, "notice": "仅返回已审核且来源当前有效的关系；无关系时不自动补造。"}


@router.get("/admin/candidates")
async def candidates(user=Depends(admin), services=Depends(get_services)):
    return {"items": await asyncio.to_thread(services.graph_repo.list)}


@router.post("/admin/candidates", status_code=201)
async def create(body: GraphCandidate, user=Depends(writable_admin), services=Depends(get_services)):
    return await services.graph.create(body)


@router.post("/admin/extract")
async def extract(body: ExtractGraphRequest, user=Depends(writable_admin), services=Depends(get_services)):
    return await services.graph.extract(str(body.version_id))


@router.post("/admin/candidates/{identifier}/publish")
async def publish(identifier: UUID, user=Depends(writable_admin), services=Depends(get_services)):
    return await services.graph.publish(str(identifier), user["id"])


@router.post("/admin/candidates/{identifier}/retire")
async def retire(identifier: UUID, user=Depends(writable_admin), services=Depends(get_services)):
    return await services.graph.retire(str(identifier), user["id"])
