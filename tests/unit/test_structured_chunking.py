"""Synthetic documents check evidence structure, not medical conclusions."""

import asyncio

import pytest

from diabetes_platform.domain.knowledge.chunking import chunk_pages


def chunks(text, strategy="structured", embedder=None, page=1):
    return asyncio.run(chunk_pages([{"page": page, "text": text}], "stable-version", "学习资料", "https://example.org", strategy, embedder))


def test_headings_and_fences_preserve_real_section_boundaries():
    result = chunks("序言内容\n# 饮食\n正文甲\n## 记录\n```python\n# 这里是代码注释\nprint('x')\n```\n末尾内容\n## 活动\n正文乙\n###### 六级\n末节内容")
    assert [row["section_path"] for row in result] == [[], ["饮食"], ["饮食", "记录"], ["饮食", "活动"], ["饮食", "活动", "六级"]]
    assert "# 这里是代码注释" in result[2]["text"]
    assert result[2]["parent_title"] == "饮食"
    assert result[0]["parent_title"] == "学习资料"
    assert all(row["title"] == "学习资料" for row in result)


@pytest.mark.parametrize("strategy,size", [("structured", 800), ("sliding", 400), ("small_to_big", 400)])
def test_budget_paragraph_sentence_and_no_cross_section_context(strategy, size):
    result = chunks("# 甲\n" + "甲段落。" * 510 + "\n\n甲章末尾\n# 乙\n乙章证据", strategy)
    assert len(result) > 2
    assert all(len(row["text"]) <= size for row in result)
    first = [row for row in result if row["section_title"] == "甲"]
    assert all("乙章证据" not in row["parent_text"] for row in first)
    assert all(len(row["parent_text"]) <= 1600 for row in result)
    assert all(row["parent_text"].endswith("…[已截断]") for row in first)
    assert [row["part"] for row in first] == list(range(1, len(first) + 1))
    assert [row["ordinal"] for row in result] == list(range(1, len(result) + 1))


def test_small_paragraphs_merge_only_within_their_actual_section():
    result = chunks("# 甲\n小段一\n\n小段二\n## 乙\n另一节短文\n# 丙\n第三节短文")
    assert len(result) == 3
    assert "小段一\n\n小段二" in result[0]["text"]
    assert len({row["section_id"] for row in result}) == 3
    assert "另一节短文" not in result[0]["parent_text"]


def test_small_to_big_late_evidence_remains_in_bounded_parent_context():
    result = chunks("# 测试章节\n" + "这是合成重复句子。" * 600 + "\n\n位于章节末尾的唯一证据XYZ", "small_to_big")
    tail = next(row for row in reversed(result) if "唯一证据XYZ" in row["text"])
    assert "唯一证据XYZ" in tail["parent_text"]
    assert len(tail["parent_text"]) <= 1600
    assert tail["parent_text"].endswith("…[已截断]")


@pytest.mark.parametrize("strategy", ["sliding", "small_to_big"])
def test_sliding_windows_share_real_tail_evidence_without_crossing_sections(strategy):
    paragraphs = [f"合成段落{index:02d}：" + chr(0x7532 + index) * 95 for index in range(12)]
    result = chunks("# 第一节\n" + "\n\n".join(paragraphs) + "\n# 第二节\n独立证据", strategy)
    first = [row for row in result if row["section_title"] == "第一节"]
    bodies = [row["text"].split("\n\n", 1)[1] for row in first]
    assert len(bodies) >= 3
    for previous, current in zip(bodies, bodies[1:]):
        shared = max((length for length in range(1, min(len(previous), len(current)) + 1) if previous[-length:] == current[:length]), default=0)
        assert shared >= 80
    assert all(len(row["text"]) <= 400 for row in result)
    assert all("独立证据" not in row["text"] + row["parent_text"] for row in first)


@pytest.mark.parametrize("strategy", ["structured", "sliding", "small_to_big"])
def test_long_paragraph_sliding_never_truncates_an_asset_url_into_a_fake_id(strategy):
    url = "/api/knowledge/versions/stable-version/assets/complete-image-01.png"
    result = chunks("# 资料\n" + "前" * 350 + f"![合成图]({url})" + "后" * 600, strategy)
    assert any(url in row["text"] for row in result)
    for row in result:
        assert set(row["asset_ids"]) <= {"complete-image-01.png"}
        if "/api/knowledge/versions/" in row["text"]:
            assert f"![合成图]({url})" in row["text"]
            assert row["asset_ids"] == ["complete-image-01.png"]
    assert all(len(row["text"]) <= (800 if strategy == "structured" else 400) for row in result)


@pytest.mark.parametrize("strategy", ["structured", "sliding", "small_to_big"])
@pytest.mark.parametrize("format", ["markdown", "html"])
def test_oversized_table_row_preserves_measurement_decimal_unit_and_header(strategy, format):
    long_value = "合成备注" * 250
    if format == "markdown":
        body = f"| 备注 | 合成读数 |\n| --- | --- |\n| {long_value} | 5.6 mmol/L |"
    else:
        body = f"<table><tr><th>备注</th><th>合成读数</th></tr><tr><td>{long_value}</td><td>5.6 mmol/L</td></tr></table>"
    result = chunks("# 数据\n" + body, strategy)
    assert any("合成读数：5.6 mmol/L" in row["text"] for row in result)
    assert "合成备注" in result[0]["text"]
    assert all(len(row["text"]) <= (800 if strategy == "structured" else 400) for row in result)


def test_long_json_code_keeps_decimal_measurement_and_unit_together():
    text = '# 合成代码\n```json\n{"description": "' + "人工合成" * 220 + '", "measurement": "5.6 mmol/L"}\n```'
    result = chunks(text, "sliding")
    assert any("5.6 mmol/L" in row["text"] for row in result)


def test_markdown_table_keeps_header_value_pairs_empty_and_extra_cells():
    result = chunks("# 记录\n| 项目 | 说明 |\n| :--- | ---: |\n| 合成指标甲 | 仅供测试 |\n| 合成指标乙 | 带\\|符号 |\n| 合成指标丙 | | 更多数据 |")
    text = "\n".join(row["text"] for row in result)
    assert "项目：合成指标甲；说明：仅供测试" in text
    assert "项目：合成指标乙；说明：带|符号" in text
    assert "项目：合成指标丙；说明：（空）；列3：更多数据" in text


def test_html_table_expands_rowspan_and_keeps_caption_and_every_row():
    result = chunks("""# 数据
<table><caption>人工合成记录</caption>
<tr><th>分组</th><th>名称</th><th>备注</th></tr>
<tr><td rowspan="2">甲组</td><td>数据一</td><td>值&amp;符号</td></tr>
<tr><td>数据二</td><td>第二行<br>文字</td></tr></table>""")
    text = "\n".join(row["text"] for row in result)
    assert "表格：人工合成记录" in text
    assert "分组：甲组；名称：数据一；备注：值&符号" in text
    assert "分组：甲组；名称：数据二；备注：第二行 文字" in text


def test_no_heading_asset_provenance_and_deterministic_identifiers():
    text = "前文。\n\n![合成图](/api/knowledge/versions/stable-version/assets/image-01.png)\n\n后文。"
    first, second = chunks(text), chunks(text)
    assert first == second
    assert first[0]["section_path"] == []
    assert first[0]["section_title"] == "正文"
    assert first[0]["asset_ids"] == ["image-01.png"]
    assert first[0]["page"] == 1
    assert chunks(text, page=2)[0]["page"] == 2
    assert chunks(" \n\n\t") == []


def test_tables_inside_fences_are_code_and_not_linearised():
    result = chunks("# 代码\n~~~md\n| 甲 | 乙 |\n| --- | --- |\n| A | B |\n~~~\n结尾")
    assert "| 甲 | 乙 |" in result[0]["text"]
    assert "表格第" not in result[0]["text"]


def test_header_only_html_table_is_not_silently_discarded():
    result = chunks("<table><tr><th>合成表头甲</th><th>合成表头乙</th></tr></table>")
    assert "表格列：合成表头甲；合成表头乙" in result[0]["text"]


def test_long_table_does_not_lose_first_or_last_row():
    body = "# 表格\n| 项目 | 值 |\n| --- | --- |\n" + "\n".join(f"| 标记{index:03d} | 数据{index:03d} |" for index in range(100))
    result = chunks(body)
    text = "\n".join(row["text"] for row in result)
    assert len(result) > 1
    assert all(f"项目：标记{index:03d}；值：数据{index:03d}" in text for index in range(100))


def test_semantic_requires_real_embeddings_and_preserves_section_metadata():
    with pytest.raises(ValueError, match="真实Embedding"):
        chunks("文字", "semantic")

    class ControlledEmbedder:
        enabled = True

        def __init__(self):
            self.calls = []

        async def embed(self, values):
            self.calls.append(values)
            return [[1.0, 0.0] if "甲" in value else [0.0, 1.0] for value in values]

    embedder = ControlledEmbedder()
    result = chunks("# 第一节\n甲段\n\n乙段\n# 第二节\n甲证据", "semantic", embedder)
    assert len(embedder.calls) == 2
    assert [row["section_title"] for row in result] == ["第一节", "第一节", "第二节"]
    assert all("第二节" not in row["parent_text"] for row in result[:2])


def test_semantic_rejects_incomplete_vector_response():
    class BrokenEmbedder:
        enabled = True

        async def embed(self, values):
            return []

    with pytest.raises(ValueError, match="数量"):
        chunks("# 第一节\n合成证据", "semantic", BrokenEmbedder())
