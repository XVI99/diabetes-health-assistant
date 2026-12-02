# 第3阶段实现；对应讲解见 doc/03 阶段教程。
"""MinerU V1 multipart tasks; persist remote handles instead of resubmitting."""

import asyncio
from urllib.parse import quote, urljoin, urlsplit

import httpx

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.documents.contracts import ParsedDocument
from diabetes_platform.infrastructure.documents.structured import (
    normalize_middle,
    read_result_archive,
)


class RemotePending(AppError):
    def __init__(self, remote):
        super().__init__("远端解析仍在执行，保留句柄后继续观察，不重复提交", 503)
        self.remote = remote


class MinerUClient:
    def __init__(
        self, base_url, api_key="", tier="standard", transport=None, total_timeout=120
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key, self.tier, self.transport = api_key, tier, transport
        self.total_timeout = total_timeout

    def same_origin_url(self, value):
        result = urljoin(self.base_url + "/", value)
        if urlsplit(result)[:2] != urlsplit(self.base_url)[:2]:
            raise AppError("解析服务返回了跨来源任务地址，已拒绝携带凭据", 502)
        return result

    async def parse(
        self,
        filename,
        content,
        remote=None,
        on_remote=None,
        *,
        ocr_mode="auto",
        page_range="",
    ):
        if ocr_mode not in {"auto", "txt", "ocr"}:
            raise AppError("未知OCR模式", 422)
        handle = remote

        async def remember(value):
            nonlocal handle
            handle = value
            if on_remote is not None:
                await on_remote(value)

        try:
            async with asyncio.timeout(self.total_timeout):
                return await self._parse(
                    filename, content, remote, remember, ocr_mode, page_range
                )
        except TimeoutError:
            if handle is not None:
                raise RemotePending(handle) from None
            raise AppError("解析服务等待超时", 503) from None

    async def cancel(self, remote):
        if not remote or not remote.get("status_url"):
            return {"confirmed": False, "reason": "远端任务标识未知，需核对服务端"}
        headers = {"Authorization": "Bearer " + self.api_key} if self.api_key else {}
        async with httpx.AsyncClient(
            timeout=10,
            trust_env=False,
            headers=headers,
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            response = await client.delete(self.same_origin_url(remote["status_url"]))
            if response.status_code != 200:
                return {
                    "confirmed": False,
                    "reason": "服务端未确认取消",
                    "status_code": response.status_code,
                }
            return {
                "confirmed": response.json().get("status") == "canceled",
                "status": response.json().get("status"),
            }

    async def _download(self, client, url):
        size, chunks = 0, []
        async with client.stream("GET", url) as response:
            if response.is_redirect:
                raise AppError("产物下载重定向已拒绝，须使用同源下载代理", 502)
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > 8 * 1024 * 1024:
                    raise AppError("解析单个产物超过8MiB上限", 413)
                chunks.append(chunk)
        return b"".join(chunks)

    async def _parse(self, filename, content, remote, on_remote, ocr_mode, page_range):
        if not self.base_url:
            raise AppError("扫描件或图片需要配置MinerU V1服务", 503)
        headers = {"Authorization": "Bearer " + self.api_key} if self.api_key else {}
        async with httpx.AsyncClient(
            timeout=90,
            trust_env=False,
            headers=headers,
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            if remote is None:
                if on_remote is not None:
                    await on_remote({"submission_state": "unknown"})
                response = await client.post(
                    self.base_url + "/v1/tasks",
                    files={"files": (filename, content)},
                    # V1 uses repeated query keys for list[str], not a CSV value.
                    params={
                        "tier": self.tier,
                        "ocr_mode": ocr_mode,
                        "page_range": page_range,
                        "output_formats": ["markdown", "middle_json", "zip"],
                    },
                )
                response.raise_for_status()
                envelope = response.json()
                remote = {
                    "status_url": self.same_origin_url(envelope["status_url"]),
                    "result_url": self.same_origin_url(envelope["result_url"]),
                    "ocr_mode": ocr_mode,
                    "page_range": page_range,
                }
                if on_remote is not None:
                    await on_remote(remote)
            if remote.get("submission_state") == "unknown":
                raise AppError(
                    "上次提交结果未知，先在解析服务核对并补充句柄，不自动重复提交", 409
                )
            for _ in range(30):
                response = await client.get(self.same_origin_url(remote["status_url"]))
                response.raise_for_status()
                status = response.json()["status"]
                if status == "completed":
                    break
                if status in {"failed", "partial", "canceled"}:
                    raise AppError("MinerU解析没有完整成功：" + status, 502)
                if status not in {"queued", "running", "pending"}:
                    raise AppError("MinerU返回未知任务状态", 502)
                await asyncio.sleep(1)
            else:
                raise RemotePending(remote)
            response = await client.get(self.same_origin_url(remote["result_url"]))
            response.raise_for_status()
            files = response.json().get("files", [])
            if len(files) != 1 or files[0].get("status") != "completed":
                raise AppError("本次单文件解析结果不完整", 502)
            outputs = files[0].get("output_files", {})
            markdown = outputs.get("markdown", {}).get("file_id")
            if not isinstance(markdown, str) or not markdown:
                raise AppError("解析结果缺少Markdown产物引用", 502)
            markdown_bytes = await self._download(
                client,
                self.base_url + "/v1/files/" + quote(markdown, safe="") + "/content",
            )
            try:
                text = markdown_bytes.decode("utf-8-sig").strip()
            except UnicodeError:
                raise AppError("MinerU正文不是UTF-8", 502) from None
            if not text:
                raise AppError("解析正文为空", 422)
            parsed = None
            archive_id = outputs.get("zip", {}).get("file_id")
            if isinstance(archive_id, str) and archive_id:
                archive = await self._download(
                    client,
                    self.base_url
                    + "/v1/files/"
                    + quote(archive_id, safe="")
                    + "/content",
                )
                parsed = await asyncio.to_thread(read_result_archive, archive)
            middle_id = outputs.get("middle_json", {}).get("file_id")
            if parsed is None and isinstance(middle_id, str) and middle_id:
                import json

                raw = await self._download(
                    client,
                    self.base_url
                    + "/v1/files/"
                    + quote(middle_id, safe="")
                    + "/content",
                )
                try:
                    parsed = normalize_middle(json.loads(raw), [])
                except (ValueError, UnicodeError, RecursionError):
                    raise AppError("MinerU结构结果无效", 502) from None
                if parsed is not None:
                    parsed.artifacts.append(
                        {
                            "name": "mineru-middle.json",
                            "media_type": "application/json",
                            "content": raw,
                        }
                    )
            if parsed is None:
                parsed = ParsedDocument(
                    [
                        {
                            "page": None,
                            "text": text,
                            "parser": "mineru_v1",
                            "notice": "无可靠逐页映射，不伪造页码或图片语义",
                        }
                    ]
                )
            elif not any(page.get("text", "").strip() for page in parsed.pages):
                parsed.pages = [
                    {
                        "page": None,
                        "text": text,
                        "parser": "mineru_v1",
                        "notice": "结构中没有正文，使用原Markdown并标记映射未知",
                    }
                ]
            parsed.artifacts.append(
                {
                    "name": "mineru-response.md",
                    "media_type": "text/markdown",
                    "content": markdown_bytes,
                }
            )
            parsed.provenance.update(
                adapter="mineru_v1",
                tier=self.tier,
                requested_ocr_mode=remote.get("ocr_mode", ocr_mode),
                requested_pages=remote.get("page_range", page_range),
            )
            return parsed
