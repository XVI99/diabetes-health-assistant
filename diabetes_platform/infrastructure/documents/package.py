"""在内存中读取Markdown资料包，不将不可信ZIP路径写入磁盘。"""

import io
import posixpath
import re
import stat
import zipfile

from diabetes_platform.core.errors import AppError

COMPRESSED_LIMIT = 8 * 1024 * 1024
EXPANDED_LIMIT = 32 * 1024 * 1024
FILE_LIMIT = 8 * 1024 * 1024
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def read_markdown_package(content, *, parser_archive=False):
    """返回(text或None, 图片列表, Markdown路径或None)。

    用户资料包必须仅含一个UTF-8 Markdown及图片。
    MinerU输出包可额外含JSON/TXT/PDF解析产物，且Markdown可能由独立端点提供。
    两种包执行同一套路径、压缩大小、展开大小及特殊文件校验。
    """
    if len(content) > COMPRESSED_LIMIT:
        raise AppError("ZIP压缩包不能超过8MiB", 413)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > 2000
                or sum(entry.file_size for entry in entries) > EXPANDED_LIMIT
            ):
                raise AppError("ZIP展开后不能超过32MiB或2000个条目", 413)
            seen, files, markdowns = set(), [], []
            for entry in entries:
                name = entry.filename.replace("\\", "/")
                clean = name.rstrip("/")
                parts = clean.split("/")
                if (
                    not clean
                    or name.startswith("/")
                    or re.match(r"^[A-Za-z]:", clean)
                    or any(part in {"", ".", ".."} for part in parts)
                    or "\x00" in clean
                    or ":" in clean
                ):
                    raise AppError("ZIP包含非法路径或路径逃逸", 422)
                normalized = posixpath.normpath(clean)
                identity = normalized.casefold()
                if identity in seen:
                    raise AppError("ZIP包含重复或大小写冲突的路径", 422)
                seen.add(identity)
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in {
                    0,
                    stat.S_IFREG,
                    stat.S_IFDIR,
                }:
                    raise AppError("ZIP不允许符号链接或特殊文件", 422)
                if entry.flag_bits & 1:
                    raise AppError("ZIP不支持加密条目，请先提供可读取的资料包", 422)
                if entry.file_size > FILE_LIMIT:
                    raise AppError("ZIP单个文件不能超过8MiB", 413)
                if entry.is_dir():
                    continue
                suffix = posixpath.splitext(normalized)[1].lower()
                allowed = IMAGE_SUFFIXES | {".md"}
                if parser_archive:
                    allowed |= {".json", ".txt", ".pdf"}
                if suffix not in allowed:
                    raise AppError(
                        "ZIP仅接受Markdown和常见图片，不接受可执行或其他文件", 422
                    )
                files.append((entry, normalized, suffix))
                if suffix == ".md":
                    markdowns.append((entry, normalized))
            if len(markdowns) > 1 or (not parser_archive and len(markdowns) != 1):
                raise AppError("ZIP必须只包含一个Markdown主文档，避免正文选择歧义", 422)
            markdown_path = markdowns[0][1] if markdowns else None
            parent = posixpath.dirname(markdown_path) if markdown_path else ""

            def read(entry):
                with archive.open(entry) as stream:
                    value = stream.read(FILE_LIMIT + 1)
                if len(value) > FILE_LIMIT:
                    raise AppError("ZIP单个文件展开后超过8MiB", 413)
                return value

            text, images = None, []
            for entry, name, suffix in files:
                if suffix == ".md":
                    try:
                        text = read(entry).decode("utf-8-sig").strip()
                    except UnicodeDecodeError as error:
                        raise AppError("ZIP内Markdown必须是UTF-8编码", 422) from error
                    if not text:
                        raise AppError("ZIP内Markdown正文为空", 422)
                elif suffix in IMAGE_SUFFIXES:
                    images.append(
                        {
                            "page": None,
                            "name": posixpath.basename(name),
                            "path": posixpath.relpath(name, parent or "."),
                            "content": read(entry),
                        }
                    )
            return text, images, markdown_path
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError) as error:
        raise AppError("ZIP文件损坏、格式不支持或条目无法完整读取", 422) from error
