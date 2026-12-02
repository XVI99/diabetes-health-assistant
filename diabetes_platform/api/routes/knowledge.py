from diabetes_platform.api.admin_dependencies import admin, writable_admin
# 第3阶段实现；对应讲解见 doc/03 阶段教程。
import asyncio
import json
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

# ruff: noqa: B008 - FastAPI dependency declarations.
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError

from diabetes_platform.api.dependencies import get_services
from diabetes_platform.api.identity_dependencies import writable_user
from diabetes_platform.api.knowledge_dependencies import (
    optional_user,
)
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.knowledge.service import reciprocal_rank_fusion
from diabetes_platform.infrastructure.retrieval.managed import lexical_search
from diabetes_platform.schemas.health import QuestionRequest
from diabetes_platform.schemas.knowledge import (
    FeedbackRequest,
    ParseOptions,
    PublicationReview,
    ReprocessRequest,
    ResumeRequest,
)

router = APIRouter(prefix="/api/knowledge", tags=["版本化知识库"])


@router.get("/admin/versions")
def versions(user=Depends(admin), services=Depends(get_services)):
    return {"items": services.knowledge_repo.document_versions()}


@router.post("/admin/import", status_code=202)
async def import_document(
    title: str = Form(min_length=1, max_length=200),
    source_url: str = Form(default=""),
    strategy: str = Form(default="structured"),
    category: str = Form(default="health_education"),
    parser_mode: Literal["structured", "auto"] = Form(default="structured"),
    source_org: str = Form(default="", max_length=200),
    issued_at: str = Form(default="", max_length=10),
    audience: str = Form(default="", max_length=500),
    file: UploadFile = File(),
    pdf_password: str | None = Form(default=None, max_length=256),
    parse_options: str = Form(default="{}", max_length=2000000),
    reuse_existing: bool = Form(default=True),
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    if category not in {"health_education", "questionnaire", "screening", "followup"}:
        raise AppError("未知知识分类", 422)
    if strategy not in {"structured", "sliding", "small_to_big", "semantic"}:
        raise AppError("未知切片策略", 422)
    if issued_at:
        try:
            if date.fromisoformat(issued_at).isoformat() != issued_at:
                raise ValueError
        except ValueError as error:
            raise AppError("发布日期须为YYYY-MM-DD", 422) from error
    if not title.strip():
        raise AppError("标题不能只含空格", 422)
    if source_url:
        parsed = urlsplit(source_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or len(source_url) > 1000
        ):
            raise AppError("来源须为无凭据的有效HTTPS地址", 422)
    try:
        options = ParseOptions.model_validate(json.loads(parse_options)).model_dump()
    except (ValueError, ValidationError, RecursionError):
        raise AppError("解析参数不合法，请检查OCR模式、页码或修正内容", 422) from None
    try:
        content = await file.read(8 * 1024 * 1024 + 1)
    finally:
        await file.close()
    return await services.ingestion.submit(
        user["id"],
        title.strip(),
        file.filename or "upload.txt",
        content,
        source_url,
        strategy,
        category,
        parser_mode,
        source_org.strip(),
        issued_at,
        audience.strip(),
        parse_options=options,
        pdf_password=pdf_password,
        reuse_existing=reuse_existing,
    )


@router.get("/admin/tasks/{task_id}")
def task(task_id: UUID, user=Depends(admin), services=Depends(get_services)):
    return services.knowledge_repo.task(str(task_id))


@router.post("/admin/tasks/{task_id}/resume")
async def resume(
    task_id: UUID,
    body: ResumeRequest | None = None,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    return await services.ingestion.resume(
        str(task_id),
        {"status_url": body.status_url, "result_url": body.result_url}
        if body and body.status_url
        else None,
        body.pdf_password if body else None,
    )


@router.post("/admin/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: UUID, user=Depends(writable_admin), services=Depends(get_services)
):
    return await services.ingestion.cancel(str(task_id))


@router.post("/admin/tasks/{task_id}/reprocess", status_code=202)
async def reprocess_task(
    task_id: UUID,
    body: ReprocessRequest,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    return await services.ingestion.reprocess(
        user["id"], str(task_id), body.model_dump(exclude={"note"}), body.note
    )


@router.get("/admin/versions/{version_id}/pdf/pages/{page_number}/preview")
async def page_preview(
    version_id: UUID,
    page_number: int,
    user=Depends(admin),
    services=Depends(get_services),
):
    version = await asyncio.to_thread(services.knowledge_repo.version, str(version_id))
    report = version.get("import_report") or {}
    task_id = report.get("task_id")
    if not task_id:
        raise AppError("该版本没有可追溯的PDF解析任务", 404)
    task = await asyncio.to_thread(services.knowledge_repo.task, task_id)
    if not task["request"]["filename"].lower().endswith(".pdf"):
        raise AppError("该版本原文件不是PDF", 422)
    raw = await services.blobs.get(task["request"]["blob"])
    preview = await services.parser.pdf.render(raw, page_number)
    return Response(
        preview["content"],
        media_type="image/png",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/admin/versions/{version_id}/publish")
async def publish(
    version_id: UUID,
    body: PublicationReview | None = None,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    version = await asyncio.to_thread(services.knowledge_repo.version, str(version_id))
    report = version.get("import_report") or {}
    if version["status"] == "draft" and report.get("index", {}).get("mode") in {
        "dense",
        "bge_m3_hybrid",
    }:
        if (
            not body
            or not all(
                value is True
                for key, value in body.model_dump().items()
                if key != "note"
            )
            or not body.note.strip()
        ):
            raise AppError("请完成全部人工核对并填写审核意见", 409)
        if report["quality"]["blockers"]:
            raise AppError("资料存在阻断问题，修正后重新导入", 409)
        if (
            not services.embedder.enabled
            or services.embedder.identity != report["index"]["model"]
        ):
            raise AppError("当前Embedding与导入模型不一致，请使用原配置或重新导入", 409)
        # 本地内存Qdrant在重启后不保留草稿点，发布前重新确认索引，失败仍保持草稿。
        await services.vectors.index(version["chunks"])
    await asyncio.to_thread(
        services.knowledge_repo.publish,
        str(version_id),
        user["id"],
        body.model_dump() if body else None,
    )
    return {"published": True}


@router.get("/admin/tasks/{task_id}/artifacts/{key}")
async def task_artifact(
    task_id: UUID, key: str, user=Depends(admin), services=Depends(get_services)
):
    artifact = await asyncio.to_thread(
        services.knowledge_repo.task_artifact, str(task_id), key
    )
    content = await services.blobs.get(key)
    return Response(
        content,
        media_type=artifact["media_type"],
        headers={
            "Content-Disposition": f'attachment; filename="{artifact["name"]}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/admin/versions/{version_id}/preview")
async def preview(
    version_id: UUID,
    body: QuestionRequest,
    user=Depends(writable_admin),
    services=Depends(get_services),
):
    version = await asyncio.to_thread(services.knowledge_repo.version, str(version_id))
    chunks = version["chunks"]
    rankings = [await asyncio.to_thread(lexical_search, chunks, body.question)]
    report = version.get("import_report") or {}
    historical = report.get("index", {})
    mode, notice = (
        "lexical",
        "仅核对当前版本的候选片段；未发布内容不会进入公开问答，本接口不生成回答。",
    )
    if historical.get("mode") in {"dense", "bge_m3_hybrid"}:
        if services.embedder.enabled and services.embedder.identity == historical.get(
            "model"
        ):
            try:
                # 内存库重启后草稿点会消失；按原模型重建并确认，不能只借用历史mode。
                await services.vectors.index(chunks)
                rankings.append(
                    await services.vectors.search(
                        body.question, allowed_versions={str(version_id)}
                    )
                )
                mode = historical["mode"]
            except Exception:  # noqa: BLE001 - Explicitly labelled preview-only fallback.
                notice += " 当前向量试检索不可用，本次已明确降级为词法检索。"
        else:
            notice += " 当前Embedding配置与导入模型不一致，本次仅执行词法检索。"
    sources = reciprocal_rank_fusion(rankings, {item["id"]: item for item in chunks})[
        :5
    ]
    return {
        "mode": mode,
        "items": sources,
        "notice": notice,
    }


@router.post("/admin/versions/{version_id}/retire")
def retire(
    version_id: UUID, user=Depends(writable_admin), services=Depends(get_services)
):
    services.knowledge_repo.retire(str(version_id))
    return {"retired": True}


def readable_version(version_id, user, services):
    version = services.knowledge_repo.version(version_id)
    if version["status"] != "published" and (
        not user or user["role"] != "admin"
    ):
        raise AppError("该资料未公开或已停用", 404)
    return version


@router.get("/versions/{version_id}")
def document(
    version_id: UUID, user=Depends(optional_user), services=Depends(get_services)
):
    return readable_version(str(version_id), user, services)


@router.get("/versions/{version_id}/assets/{key}")
async def asset(
    version_id: UUID,
    key: str,
    user=Depends(optional_user),
    services=Depends(get_services),
):
    version = await asyncio.to_thread(readable_version, str(version_id), user, services)
    if not any(item["key"] == key for item in version["assets"]):
        raise AppError("该版本没有此对象", 404)
    content = await services.blobs.get(key)
    record = next(item for item in version["assets"] if item["key"] == key)
    media_type = record.get("media_type", "application/octet-stream")
    inline_image = record.get("kind") == "image" and media_type in {
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
    }
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": ("inline" if inline_image else "attachment")
            + '; filename="knowledge-asset.bin"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/feedback", status_code=201)
def feedback(
    body: FeedbackRequest, user=Depends(writable_user), services=Depends(get_services)
):
    return services.knowledge_repo.feedback(
        user["id"], body.trace_id, body.category, body.comment
    )
