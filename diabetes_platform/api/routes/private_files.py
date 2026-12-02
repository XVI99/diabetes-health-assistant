"""No anonymous, admin bypass, public object URLs, or cloud processing routes."""
# ruff: noqa: B008

from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile

from diabetes_platform.api.dependencies import get_services
from diabetes_platform.api.identity_dependencies import (
    COOKIE_NAME,
    current_user,
    writable_user,
)
from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.security.file_cipher import MAX_FILE_BYTES
from diabetes_platform.schemas.private_files import (
    FileGrantRequest,
    PrivateParseRequest,
)


def no_cache(response: Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"


router = APIRouter(
    prefix="/api/me/files", tags=["个人加密资料"], dependencies=[Depends(no_cache)]
)


@router.get("/status")
def status(user=Depends(current_user), services=Depends(get_services)):
    return {
        "configured": bool(services.file_keys.url),
        "encryption": "AES-256-GCM",
        "storage": "minio" if services.private_blobs.remote else "local_encrypted",
        "public_bucket": services.settings.minio_bucket,
        "private_bucket": services.settings.minio_private_bucket,
        "cloud_processing": False,
    }


@router.get("")
def files(
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0),
    user=Depends(current_user),
    services=Depends(get_services),
):
    return {"items": services.file_repo.list_files(user["id"], limit, offset)}


@router.post("", status_code=201)
async def upload(
    request: Request,
    file: UploadFile = File(),
    consent_to_store: bool = Form(),
    user=Depends(writable_user),
    services=Depends(get_services),
):
    if not consent_to_store:
        raise AppError("请先同意加密保存个人资料", 422)
    try:
        content = await file.read(MAX_FILE_BYTES + 1)
    finally:
        await file.close()
    return await services.personal_files.upload(
        user["id"], request.cookies[COOKIE_NAME], user["csrf"], content
    )


@router.post("/{file_id}/content")
async def content(
    file_id: UUID,
    request: Request,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    row, data = await services.personal_files.download(
        user["id"], str(file_id), request.cookies[COOKIE_NAME], user["csrf"]
    )
    extension = {
        "application/pdf": "pdf",
        "image/png": "png",
        "image/jpeg": "jpg",
        "text/plain": "txt",
    }[row["media_type"]]
    # Attachment only: uploaded text cannot execute as HTML/JS on the application origin.
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="report-{file_id}.{extension}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{file_id}/grants", status_code=201)
def grant(
    file_id: UUID,
    body: FileGrantRequest,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    return services.file_repo.grant(
        user["id"], str(file_id), body.recipient_username, body.expires_in_minutes
    )


@router.get("/{file_id}/grants")
def grants(file_id: UUID, user=Depends(current_user), services=Depends(get_services)):
    return {"items": services.file_repo.grants(user["id"], str(file_id))}


@router.delete("/{file_id}/grants/{grant_id}")
def revoke(
    file_id: UUID,
    grant_id: UUID,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    services.file_repo.revoke(user["id"], str(file_id), str(grant_id))
    return {"revoked": True}


@router.get("/{file_id}/audit")
def audit(file_id: UUID, user=Depends(current_user), services=Depends(get_services)):
    return {"items": services.file_repo.audit_events(user["id"], str(file_id))}


@router.delete("/{file_id}")
async def delete_file(
    file_id: UUID,
    request: Request,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    await services.personal_files.delete(
        user["id"], str(file_id), request.cookies[COOKIE_NAME], user["csrf"]
    )
    return {"deleted": True}


@router.post("/{file_id}/parses", status_code=202)
async def parse_pdf(
    file_id: UUID,
    body: PrivateParseRequest,
    request: Request,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    return await services.personal_parsing.submit(
        user["id"], str(file_id), request.cookies[COOKIE_NAME], user["csrf"], body
    )


@router.get("/{file_id}/parses")
def parse_jobs(
    file_id: UUID, user=Depends(current_user), services=Depends(get_services)
):
    return {"items": services.personal_parsing.repo.list(user["id"], str(file_id))}


@router.post("/{file_id}/parses/{job_id}/result")
async def parse_result(
    file_id: UUID,
    job_id: UUID,
    request: Request,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    data = await services.personal_parsing.result(
        user["id"],
        str(file_id),
        str(job_id),
        request.cookies[COOKIE_NAME],
        user["csrf"],
    )
    return Response(
        data,
        media_type="application/json",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="parsed-{job_id}.json"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{file_id}/parses/{job_id}")
async def revoke_parse(
    file_id: UUID,
    job_id: UUID,
    user=Depends(writable_user),
    services=Depends(get_services),
):
    await services.personal_parsing.revoke(user["id"], str(file_id), str(job_id))
    return {"revoked": True}
