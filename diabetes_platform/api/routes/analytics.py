# 第5阶段实现；对应讲解见 doc/05 阶段教程。

from fastapi import APIRouter, Depends

from diabetes_platform.api.admin_dependencies import writable_admin
from diabetes_platform.api.dependencies import get_services
from diabetes_platform.domain.analytics.planning import draft_query
from diabetes_platform.schemas.analytics import (
    AnalyticsQuery,
    CompareQuery,
    MetadataSearch,
    NaturalQuery,
)
from diabetes_platform.schemas.attribution import AttributionQuery, OverviewQuery

router = APIRouter(prefix="/api/analytics", tags=["授权汇总问数"])


@router.post("/catalog")
async def catalog(user=Depends(writable_admin), services=Depends(get_services)):
    definitions = await services.analytics_repo.acatalog()
    return {
        "metrics": definitions["metrics"],
        "fields": {
            name: value["meaning"] for name, value in definitions["fields"].items()
        },
        "values": await services.analytics_repo.avalues(),
        "source": await services.analytics_repo.ainfo(),
        "metadata": {
            "origin": definitions["origin"],
            "sha256": definitions["sha256"],
            "table": definitions["table"],
            "methods": services.metadata_index.methods,
            "kibana_url": getattr(services.settings, "kibana_url", ""),
        },
    }


@router.post("/natural/plan")
async def natural_plan(
    body: NaturalQuery, user=Depends(writable_admin), services=Depends(get_services)
):
    return await draft_query(
        body,
        services.analytics_repo,
        services.metadata_index,
        services.gateway,
        services.settings.mode,
    )


@router.post("/natural/query")
async def natural_query(
    body: NaturalQuery, user=Depends(writable_admin), services=Depends(get_services)
):
    plan = await draft_query(
        body,
        services.analytics_repo,
        services.metadata_index,
        services.gateway,
        services.settings.mode,
    )
    if plan["status"] == "needs_clarification":
        return plan
    result = await services.data_agent.run(AnalyticsQuery.model_validate(plan["plan"]))
    return {**plan, "status": "completed", "result": result}


@router.post("/warehouse/catalog")
async def warehouse_catalog(
    user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.analytics_repo.aquery_catalog()


@router.post("/metadata/search")
async def metadata_search(
    body: MetadataSearch, user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.metadata_index.inspect(body.question, body.method)


@router.post("/metadata/compare")
async def metadata_compare(
    body: MetadataSearch, user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.metadata_index.compare(body.question)


@router.post("/query")
async def query(
    body: AnalyticsQuery, user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.data_agent.run(body)


@router.post("/compare")
async def compare(
    body: CompareQuery, user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.data_agent.compare(body)


@router.post("/attribution")
async def attribution(
    body: AttributionQuery,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    return await services.attribution_agent.run(body)


@router.post("/overview")
async def overview(
    body: OverviewQuery, user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.business_dashboard.overview(body)
