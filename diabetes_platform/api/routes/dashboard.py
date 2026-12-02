from datetime import date

from fastapi import APIRouter, Depends

from diabetes_platform.api.dependencies import get_services

router = APIRouter()


@router.get("/api/dashboard")
def dashboard(start: date | None = None, end: date | None = None, services=Depends(get_services)):
    return services.dashboard.overview(start, end)