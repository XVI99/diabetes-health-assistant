"""资料包与解析分流边界；所有资料和服务响应均在测试内构造。"""

import asyncio
import io
import stat
import struct
import zipfile

import httpx
import pytest

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.documents.mineru import MinerUClient
from diabetes_platform.infrastructure.documents.package import read_markdown_package
from diabetes_platform.infrastructure.documents.parser import DocumentParser


def make_pdf():
    import pymupdf

    with pymupdf.open() as document:
        document.new_page().insert_text((40, 40), "Diabetes education content.")
        return document.tobytes()


def make_package(entries):
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, value in entries:
            archive.writestr(name, value)
    return result.getvalue()


def test_markdown_package_returns_paths_relative_to_nested_document():
    content = make_package(
        [
            ("manual/readme.md", "# 筛查\n![流程](images/chart.png)"),
            ("manual/images/chart.png", b"test-image"),
            ("other/chart.png", b"other-image"),
        ]
    )
    text, images, name = read_markdown_package(content)
    assert text.startswith("# 筛查") and name == "manual/readme.md"
    assert [image["path"] for image in images] == [
        "images/chart.png",
        "../other/chart.png",
    ]
    assert images[0]["name"] == images[1]["name"] == "chart.png"
    assert images[0]["content"] != images[1]["content"]


@pytest.mark.parametrize(
    "bad_path",
    [
        "../escape.png",
        "/absolute.png",
        "a/../escape.png",
        "C:/escape.png",
        "a\\..\\escape.png",
        "a:file.png",
    ],
)
def test_package_rejects_path_traversal(bad_path):
    with pytest.raises(AppError, match="非法路径"):
        read_markdown_package(
            make_package([("readme.md", "正文"), (bad_path, b"image")])
        )


@pytest.mark.parametrize(
    "entries,reason",
    [
        ([("a.md", "a"), ("b.md", "b")], "一个Markdown"),
        ([("a.md", "a"), ("images/A.png", b"a"), ("images/a.png", b"b")], "大小写冲突"),
        ([("a.md", "a"), ("run.exe", b"MZ")], "可执行"),
        ([("image.png", b"x")], "一个Markdown"),
    ],
)
def test_package_rejects_ambiguous_documents_and_extra_files(entries, reason):
    with pytest.raises(AppError, match=reason):
        read_markdown_package(make_package(entries))


def test_package_rejects_symlink_and_encrypted_entry():
    link = zipfile.ZipInfo("linked.png")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(AppError, match="符号链接"):
        read_markdown_package(
            make_package([("readme.md", "正文"), (link, "../target")])
        )
    content = bytearray(make_package([("readme.md", "正文")]))
    # 中央目录的general purpose flag置为encrypted；校验在解压前即应拒绝。
    offset = content.index(b"PK\x01\x02")
    struct.pack_into("<H", content, offset + 8, 1)
    with pytest.raises(AppError, match="加密"):
        read_markdown_package(content)


def test_package_rejects_declared_zip_bomb_before_reading_and_bad_utf8():
    content = bytearray(make_package([("readme.md", "正文")]))
    offset = content.index(b"PK\x01\x02")
    struct.pack_into("<I", content, offset + 24, 33 * 1024 * 1024)
    with pytest.raises(AppError, match="32MiB"):
        read_markdown_package(content)
    with pytest.raises(AppError, match="UTF-8"):
        read_markdown_package(make_package([("readme.md", b"\xff\xfe")]))


def test_structured_pdf_requires_mineru_and_never_falls_back_to_text_parser():
    parser = DocumentParser(MinerUClient(""))
    with pytest.raises(AppError, match="需要配置MinerU"):
        # 即使是有文本PDF，结构模式也不能用pypdf输出冒充结构恢复。
        asyncio.run(parser.parse("text.pdf", make_pdf(), parser_mode="structured"))


def test_document_parser_accepts_package_and_explicit_structured_route():
    class RemoteParser:
        def __init__(self):
            self.calls = []

        async def parse(self, filename, content, remote=None, on_remote=None):
            self.calls.append((filename, remote))
            return [{"page": None, "text": "# 结构化标题", "parser": "mineru_v1"}], []

    remote = RemoteParser()
    parser = DocumentParser(remote)
    pages, _ = asyncio.run(
        parser.parse("health.zip", make_package([("health.md", "# 资料")]))
    )
    assert pages[0]["parser"] == "markdown_zip"
    assert remote.calls == []
    pages, _ = asyncio.run(
        parser.parse("health.pdf", make_pdf(), parser_mode="structured")
    )
    assert pages[0]["parser"] == "mineru_v1"
    assert remote.calls == [("health.pdf", None)]


def test_auto_native_text_explicitly_reports_layout_limit():
    pages, images = asyncio.run(
        DocumentParser(MinerUClient("")).parse("text.pdf", make_pdf())
    )
    assert pages[0]["parser"] == "pymupdf_native"
    assert "未恢复完整标题" in pages[0]["notice"] and images == []


def test_mineru_archive_keeps_full_path_and_nested_markdown_base():
    package = make_package(
        [
            ("output/full.md", "![图](images/chart.png)"),
            ("output/images/chart.png", b"one"),
            ("output/other/chart.png", b"two"),
            ("output/content_list.json", "[]"),
        ]
    )

    def handler(request):
        path = request.url.path
        if path == "/v1/tasks":
            return httpx.Response(
                200, json={"status_url": "/status", "result_url": "/result"}
            )
        if path == "/status":
            return httpx.Response(200, json={"status": "completed"})
        if path == "/result":
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "status": "completed",
                            "output_files": {
                                "markdown": {"file_id": "md"},
                                "zip": {"file_id": "zip"},
                            },
                        }
                    ]
                },
            )
        if path == "/v1/files/md/content":
            return httpx.Response(200, text="![图](data:image/png;base64,b25l)")
        if path == "/v1/files/zip/content":
            return httpx.Response(200, content=package)
        return httpx.Response(404)

    pages, images = asyncio.run(
        MinerUClient(
            "http://mineru.local", transport=httpx.MockTransport(handler)
        ).parse("health.pdf", b"test")
    )
    assert [image["path"] for image in images] == [
        "images/chart.png",
        "other/chart.png",
    ]
    assert pages[0]["text"] == "![图](images/chart.png)"
    assert "base64" not in pages[0]["text"]
