"""Administrator-only behavior review inside the management console."""
# ruff: noqa: B008 - FastAPI dependency declarations.

from fastapi import APIRouter, Depends, Response

from diabetes_platform.api.admin_dependencies import admin, writable_admin
from diabetes_platform.api.dependencies import get_services
from diabetes_platform.schemas.evaluation import (
    AIReviewSubmission,
    ReviewDraft,
    ReviewVersion,
)


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/admin/evaluations", tags=["问答评测"], dependencies=[Depends(no_cache)]
)


@router.get("")
def list_runs(user=Depends(admin), services=Depends(get_services)):
    return services.evaluations.list_runs(user)


@router.get("/{run_id}")
def detail(run_id: str, user=Depends(admin), services=Depends(get_services)):
    return services.evaluations.detail(run_id, user)


@router.put("/{run_id}/review")
def save(
    run_id: str,
    body: ReviewDraft,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    return services.evaluations.save(run_id, user, body)


@router.post("/{run_id}/submit")
def submit(
    run_id: str,
    body: ReviewVersion,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    return services.evaluations.submit(run_id, user, body)


@router.get("/{run_id}/export")
def export(run_id: str, user=Depends(admin), services=Depends(get_services)):
    return services.evaluations.export(run_id, user)


@router.post("/{run_id}/ai-review/submit")
def submit_ai_review(
    run_id: str,
    body: AIReviewSubmission,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    return services.evaluations.submit_ai_review(run_id, user, body)
