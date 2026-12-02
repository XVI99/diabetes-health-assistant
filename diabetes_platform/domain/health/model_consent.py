"""Gate the entire QA operation before retrieval, rewrite or model transmission."""

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

from diabetes_platform.core.errors import AppError

_permission = ContextVar("health_model_permission", default=None)
NOTICE_VERSION = "health-model-transmission-v2"


def disclosure(settings, mode=None):
    mode = mode or settings.mode
    recipients = []
    bindings = []
    candidates = [
        (
            "回答、建议、问题改写及HyDE",
            settings.model,
            settings.base_url,
            mode == "live",
        ),
        (
            "问题向量化",
            settings.embedding_model,
            settings.embedding_base_url,
            settings.embedding_backend == "api" and bool(settings.embedding_model),
        ),
        ("向量检索", "Qdrant", settings.qdrant_url, bool(settings.qdrant_url)),
        ("可选图谱检索", "Neo4j", settings.neo4j_uri, bool(settings.graph_rag_enabled)),
        (
            "可选联网搜索（仅规范概念与意图词）",
            "MCP",
            settings.web_search_url,
            bool(settings.web_search_enabled),
        ),
    ]
    for purpose, model, url, enabled in candidates:
        if enabled:
            endpoint = urlsplit(url)
            # Never expose credentials, query strings or endpoint paths to the browser.
            host = endpoint.hostname or "未配置地址"
            if endpoint.port:
                host += f":{endpoint.port}"
            recipients.append({"purpose": purpose, "model": model, "host": host})
            bindings.append([purpose, model, url])
    raw = json.dumps([NOTICE_VERSION, mode, bindings], ensure_ascii=False).encode()
    return {
        "notice_id": hashlib.sha256(raw).hexdigest(),
        "required": bool(recipients),
        "recipients": recipients,
        "notice": "仅授权本次请求：按所选范围发送问题、测评背景、必要会话及历史话题摘要；长期偏好(memory)与个人统计(analysis)须单独纳入本次范围。不包含个人PDF。保存授权不等于外发授权。撤销或取消不能收回已经发出的内容。",
    }


def validate_consent(notice, consent, *, assessment=False, history=False, memory=False, analysis=False):
    if not notice["required"]:
        return
    required = {"question"}
    if assessment:
        required.add("assessment")
    if history:
        required.add("history")
    if memory:
        required.add("memory")
    if analysis:
        required.add("analysis")
    if consent is None or consent.accepted is not True:
        raise AppError("请单独确认本次模型外发授权；未同意不会发送问题和个人背景", 403)
    if consent.notice_id != notice["notice_id"]:
        raise AppError("模型服务配置或授权说明已变化，请刷新后重新确认", 409)
    if not required.issubset(set(consent.scopes)):
        raise AppError("本次授权未包含所需的测评或历史消息范围，请重新确认", 403)


@contextmanager
def permitted(notice, consent, *, assessment=False, history=False, memory=False, analysis=False):
    validate_consent(notice, consent, assessment=assessment, history=history, memory=memory, analysis=analysis)
    token = _permission.set((notice, consent))
    try:
        yield
    finally:
        _permission.reset(token)


def ensure_scoped_permission(settings):
    """Nested remote adapters may call this only inside a request-scoped gate."""
    permission = _permission.get()
    if permission is not None:
        validate_consent(disclosure(settings), permission[1])


def check_generation(settings, context):
    permission = _permission.get()
    notice = disclosure(settings)
    consent = permission[1] if permission else None
    validate_consent(
        notice,
        consent,
        assessment=bool(context.get("questionnaire") or context.get("prediction")),
        history=bool(context.get("history") or context.get("conversation_summary")),
        memory=bool(context.get("preferences")),
        analysis=bool(context.get("personal_analysis")),
    )


def require_operation(notice, *, assessment=False, history=False, memory=False, analysis=False):
    permission = _permission.get()
    validate_consent(
        notice,
        permission[1] if permission else None,
        assessment=assessment,
        history=history,
        memory=memory,
        analysis=analysis,
    )
