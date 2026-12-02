"""Bounded concurrency, timeout and process memory for untrusted PDF inspection."""

import asyncio
import multiprocessing
import threading
import time

import psutil

from diabetes_platform.infrastructure.documents.contracts import PDFCheckError
from diabetes_platform.infrastructure.documents.pdf_worker import run_worker


class PDFTools:
    def __init__(self, settings=None):
        self.options = {
            "max_bytes": 8 * 1024 * 1024,
            "max_pages": getattr(settings, "pdf_max_pages", 200),
            "max_pixels": getattr(settings, "pdf_max_pixels", 12_000_000),
            "max_characters": 300_000,
            "tables": True,
            "tessdata_dir": str(
                getattr(settings, "pdf_tessdata_dir", "artifacts/models/tessdata")
            ),
            "ocr_languages": getattr(settings, "pdf_ocr_languages", "eng+chi_sim"),
        }
        self.timeout = getattr(settings, "pdf_timeout_seconds", 90)
        self.memory_bytes = getattr(settings, "pdf_memory_mib", 768) * 1024 * 1024
        self.semaphore = asyncio.Semaphore(2)

    def _execute(self, action, content, payload, dpi=None, stop=None):
        context = multiprocessing.get_context("spawn")
        reader, writer = context.Pipe(duplex=False)
        options = {**self.options, **({"dpi": dpi} if dpi else {})}
        process = context.Process(
            target=run_worker,
            args=(writer, action, content, payload, options),
            daemon=True,
        )
        process.start()
        writer.close()
        started = time.monotonic()
        try:
            child = psutil.Process(process.pid)
            while not reader.poll(0.05):
                if stop and stop.is_set():
                    raise PDFCheckError("pdf_canceled", "PDF处理已取消", status=409)
                if time.monotonic() - started > self.timeout:
                    raise PDFCheckError(
                        "pdf_timeout", "PDF预检超时，请拆分或检查文件", status=408
                    )
                if not process.is_alive():
                    raise PDFCheckError("pdf_worker_exit", "PDF处理进程异常结束")
                try:
                    if child.memory_info().rss > self.memory_bytes:
                        raise PDFCheckError(
                            "pdf_memory_limit",
                            "PDF处理超过内存上限，请拆分文件",
                            status=413,
                        )
                except psutil.NoSuchProcess:
                    pass
            result = reader.recv()
            if "error" in result:
                raise PDFCheckError(
                    result["error"], result["message"], result.get("report")
                )
            return result
        except EOFError:
            raise PDFCheckError(
                "pdf_worker_exit", "PDF处理进程未返回完整结果"
            ) from None
        finally:
            reader.close()
            if process.is_alive():
                process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
            process.close()

    async def prepare(self, content, password=None):
        async with self.semaphore:
            return await self._run("inspect", content, password)

    async def render(self, content, page, dpi=144):
        async with self.semaphore:
            return await self._run("render", content, page, dpi)

    async def private_parse(self, content, options):
        async with self.semaphore:
            return await self._run("private_parse", content, options)

    async def _run(self, action, content, payload, dpi=None):
        stop = threading.Event()
        future = asyncio.create_task(
            asyncio.to_thread(self._execute, action, content, payload, dpi, stop)
        )
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            stop.set()
            try:
                await asyncio.shield(future)
            except PDFCheckError:
                pass
            raise
