"""只用内存对象存储和假视觉模型验证导入富化；绝不访问云服务。"""

import asyncio
import sys
from types import SimpleNamespace

import pytest

from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.knowledge.import_process.enrichment import (
    enrich_topics,
    inspect_local_image_references,
    process_images,
)
from diabetes_platform.infrastructure.llm.ingestion import VisionCaptioner


class MemoryBlobs:
    def __init__(self):
        self.values = []

    async def put(self, content, media_type):
        self.values.append((content, media_type))
        return f"{len(self.values):032x}"


class FakeVision:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def describe(self, content, media_type, context):
        self.calls.append((content, media_type, context))
        if self.fail:
            raise RuntimeError("模拟providersecret，不应写入产物")
        return "图中列出血糖检查与随访步骤。"


def test_full_path_disambiguates_equal_image_names_and_keeps_context():
    original = [{"page": 1, "text": "# 随访检查\n说明检查安排。\n![流程](a/chart.png)"}]
    images = [
        {"page": 1, "name": "chart.png", "path": path, "content": path.encode()}
        for path in ("a/chart.png", "b/chart.png")
    ]
    blobs, vision = MemoryBlobs(), FakeVision()
    pages, assets, warnings = asyncio.run(
        process_images(original, images, "v1", blobs, vision)
    )
    assert "![流程](/api/knowledge/versions/v1/assets/" in pages[0]["text"]
    assert "图片辅助描述（模型生成，待审核）" in pages[0]["text"]
    assert assets[0]["referenced"] and not assets[1]["referenced"]
    assert "随访检查" in vision.calls[0][2]
    assert all("content" not in asset for asset in assets)
    assert original[0]["text"].endswith("a/chart.png)")  # 输入页不被修改。
    assert any("未能与正文引用关联" in warning for warning in warnings)


def test_ambiguous_basename_never_links_wrong_image_and_remote_not_fetched():
    text = "![不明确](chart.png)\n![远程](https://example.com/remote.png)\n![缺图](missing.png)"
    images = [
        {"name": "chart.png", "path": path, "content": b"test"}
        for path in ("a/chart.png", "b/chart.png")
    ]
    pages, assets, warnings = asyncio.run(
        process_images([{"page": None, "text": text}], images, "v1", MemoryBlobs())
    )
    assert pages[0]["text"] == text
    assert not any(asset["referenced"] for asset in assets)
    assert any("多个同名候选" in warning for warning in warnings)
    assert any("missing.png" in warning for warning in warnings)
    assert not any("remote.png" in warning for warning in warnings)


def test_reference_style_and_percent_encoded_paths_are_replaced():
    pages, assets, _ = asyncio.run(
        process_images(
            [{"text": "![图示][流程]\n\n[流程]: <images/随访%20图.png>"}],
            [
                {
                    "name": "随访 图.png",
                    "path": "images/随访 图.png",
                    "content": b"image",
                }
            ],
            "v1",
            MemoryBlobs(),
        )
    )
    assert "![图示](/api/knowledge/versions/v1/assets/" in pages[0]["text"]
    assert assets[0]["caption_status"] == "not_configured"
    assert assets[0]["caption"] == ""


def test_pypdf_append_explicitly_marks_inexact_location_and_failure_is_visible():
    pages, assets, warnings = asyncio.run(
        process_images(
            [{"page": 2, "text": "随访正文", "parser": "pypdf"}],
            [{"page": 2, "name": "scan.jpg", "content": b"image"}],
            "v1",
            MemoryBlobs(),
            FakeVision(fail=True),
        )
    )
    assert "原文位置未恢复" in pages[0]["text"]
    assert assets[0]["referenced"]
    assert assets[0]["caption_status"] == "failed"
    assert any("附图位置不精确" in warning for warning in warnings)
    assert any("视觉描述失败" in warning for warning in warnings)
    assert "providersecret" not in str(warnings)


def test_dictionary_terms_require_verbatim_chunk_evidence_and_keep_multi_topics():
    chunks = [
        {"text": "HbA1c（糖化血红蛋白）用于检查。随访时讨论饮食与身体活动。"},
        {"text": "第二段没有相关术语。"},
    ]
    result = enrich_topics(chunks, "health_education")
    assert result["method"] == "curated_dictionary"
    assert {"筛查检查", "随访管理", "饮食管理", "活动管理"} <= set(chunks[0]["topics"])
    assert chunks[1]["terms"] == [] and chunks[1]["topics"] == []
    assert all(term["evidence"] in chunks[0]["text"] for term in chunks[0]["terms"])
    assert {
        term["canonical"]
        for term in chunks[0]["terms"]
        if term["name"] in {"HbA1c", "糖化血红蛋白"}
    } == {"糖化血红蛋白"}
    assert "relations" not in result and "diagnosis" not in result


def test_vision_disabled_model_does_not_call_sdk(monkeypatch):
    monkeypatch.setitem(sys.modules, "litellm", None)
    captioner = VisionCaptioner(SimpleNamespace(mode="demo", vision_model="configured"))
    assert not captioner.enabled
    with pytest.raises(ModelUnavailable, match="未启用"):
        asyncio.run(captioner.describe(b"image", "image/png", "背景"))


def test_generated_caption_is_not_source_for_document_terms():
    chunks = [
        {
            "text": "文档正文没有相应术语。\n\n> 图片辅助描述（模型生成，待审核）：HbA1c与饮食随访。"
        }
    ]
    result = enrich_topics(chunks, "health_education")
    assert result["topics"] == [] and chunks[0]["terms"] == []


def test_image_inspection_ignores_code_examples_and_understands_real_references():
    text = """# 正文
```markdown
![示例](not-real.png)
```
~~~
<img src="also-not-real.png">
~~~
行内代码 `![例](inline.png)`。
![实际][ref]
[ref]: images/real.png
![缺失引用][undefined]
<img alt="HTML附图" src="images/html.png">
![远程](https://example.org/remote.png)
"""
    assert inspect_local_image_references(text) == [
        "images/real.png",
        "",
        "images/html.png",
    ]


def test_html_image_converts_to_controlled_reference_without_rewriting_code():
    text = '```\n![示例](fake.png)\n```\n<img src="images/chart(1).png" alt="附图">'
    pages, assets, warnings = asyncio.run(
        process_images(
            [{"text": text}],
            [
                {
                    "name": "chart(1).png",
                    "path": "images/chart(1).png",
                    "content": b"image",
                }
            ],
            "v1",
            MemoryBlobs(),
        )
    )
    assert "![附图](/api/knowledge/versions/v1/assets/" in pages[0]["text"]
    assert "![示例](fake.png)" in pages[0]["text"]
    assert assets[0]["referenced"]
    assert not any("fake.png" in warning for warning in warnings)


def test_live_vision_uses_only_independently_configured_endpoint(monkeypatch):
    calls = []

    async def completion(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="图中为随访流程。"))
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    settings = SimpleNamespace(
        mode="live",
        vision_model="openai/vision-example",
        vision_base_url="http://127.0.0.1:5009/v1",
        vision_api_key="test-only",
    )
    assert (
        asyncio.run(VisionCaptioner(settings).describe(b"image", "image/png", "背景"))
        == "图中为随访流程。"
    )
    assert calls[0]["api_base"] == settings.vision_base_url
    assert calls[0]["messages"][1]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert calls[0]["num_retries"] == 0
