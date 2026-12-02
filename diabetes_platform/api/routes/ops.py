# 第8阶段实现；对应讲解见 doc/08 阶段教程。
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from diabetes_platform.api.dependencies import get_services
from diabetes_platform.api.admin_dependencies import admin

router = APIRouter(tags=["运行与验收"])


@router.get("/ready")
def ready(services=Depends(get_services)):
    available = services.predictor.model is not None
    return JSONResponse(
        {"ready": available, "scope": "local_predictor_not_cloud_or_optional_services"},
        status_code=200 if available else 503,
    )


@router.get("/api/ops/metrics")
def metrics(request: Request, user=Depends(admin)):
    return request.app.state.telemetry.snapshot()
