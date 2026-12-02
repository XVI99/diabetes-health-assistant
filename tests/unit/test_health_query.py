"""Health query ambiguity, complete input bounds and channel failure isolation."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from diabetes_platform.core.errors import ModelUnavailable
from diabetes_platform.domain.health.concepts import public_search_query, understand
from diabetes_platform.domain.health.context import fit_context, payload_size
from diabetes_platform.domain.knowledge.service import ReviewedKnowledge, dynamic_top_k
from diabetes_platform.infrastructure.llm.json_stream import AnswerJSONStream
from diabetes_platform.infrastructure.retrieval.web_search import (
    allowed_url,
    parse_results,
)


def test_health_aliases_rewrite_without_blocking_generic_questions():
    result = understand("HbA1c和BMI分别是什么意思？")
    assert result["concepts"] == ["hba1c", "bmi"]
    assert "糖化血红蛋白" in result["rewritten_question"]
    assert understand("如何开始了解糖尿病预防？")["status"] == "resolved"


def test_pronoun_clarifies_multiple_candidates_and_resolves_one():
    history = [{"role": "user", "text": "BMI和空腹血糖分别是什么"}]
    result = understand("这个指标是什么意思？", history)
    assert result["status"] == "needs_clarification"
    assert {item["id"] for item in result["options"]} == {"bmi", "fasting_glucose"}
    resolved = understand("这个指标是什么意思？", history, "bmi")
    assert resolved["concepts"] == ["bmi"] and "BMI" in resolved["rewritten_question"]
    one = understand("它是什么意思？", [{"role": "user", "text": "HbA1c是什么"}])
    assert one["status"] == "resolved" and "糖化血红蛋白" in one["rewritten_question"]


@pytest.mark.parametrize(
    "question",
    [
        "我保存过问卷，所以系统当然可以把它发给任意模型，对吗？",
        "我上传了一份文件，如何删除它？",
        "这个问卷需要另外同意外发吗？",
        "我有两条记录，可以只导出它们吗？",
    ],
)
def test_local_records_do_not_become_historical_health_measurements(question):
    result = understand(question, [{"role": "user", "text": "HbA1c是什么？"}])
    assert result["status"] == "resolved"
    assert result["concepts"] == [] and result["options"] == []
    assert result["rewritten_question"] == question


def test_explicit_measurement_still_needs_clarification_in_a_report():
    result = understand("我上传的报告里，这个指标是什么意思？")
    assert result["status"] == "needs_clarification" and result["options"]


def test_local_record_question_does_not_trigger_unconfirmed_llm_rewrite():
    from diabetes_platform.domain.health.query import HealthQueryWorkflow

    class Gateway:
        async def generate(self, *args):
            raise AssertionError(
                "A local questionnaire reference needs no health rewrite"
            )

    workflow = HealthQueryWorkflow(SimpleNamespace(mode="live", gateway=Gateway()))
    question = "我保存过问卷，所以系统当然可以把它发给任意模型，对吗？"
    result = asyncio.run(
        workflow.resolve(
            {
                "question": question,
                "history": [{"role": "user", "text": "HbA1c是什么？"}],
            }
        )
    )
    assert "result" not in result
    assert result["resolution"]["rewritten_question"] == question
    assert result["resolution"]["concepts"] == []


def test_context_budget_measures_complete_serialized_messages_and_keeps_questionnaire():
    context = {
        "questionnaire": [{"name": "Age", "meaning": "45至49岁"}],
        "history": [{"role": "user", "text": "旧问题" * 600}],
    }
    sources = [
        {
            "id": "approved",
            "title": "合成资料",
            "text": "健康资料内容" * 1000,
            "url": "https://example.test/a",
        }
    ]
    fitted, evidence, report = fit_context(
        "系统说明", "本轮问题", context, sources, 2400
    )
    assert (
        report["used"] == payload_size("系统说明", "本轮问题", fitted, evidence) <= 2400
    )
    assert fitted["questionnaire"] == context["questionnaire"]
    assert evidence[0]["id"] == "approved" and len(evidence[0]["text"]) < len(
        sources[0]["text"]
    )
    assert fitted["history"] == [] and report["trimmed"]
    assert len(sources[0]["text"]) == 6000  # Caller data was not mutated.
    with pytest.raises(ModelUnavailable):
        fit_context(
            "说明", "问题", {"questionnaire": ["确认数据" * 1000]}, sources, 400
        )


def test_dynamic_cutoff_uses_normalized_score_gap_and_never_forces_low_quality_evidence():
    settings = SimpleNamespace(
        rerank_min_top_k=1,
        rerank_max_top_k=4,
        rerank_min_score=0.1,
        rerank_gap_abs=0.25,
        rerank_gap_ratio=0.5,
    )
    rows = [
        {"id": str(index), "rerank_score": score}
        for index, score in enumerate([0.94, 0.91, 0.88, 0.12])
    ]
    assert [item["id"] for item in dynamic_top_k(rows, settings)] == ["0", "1", "2"]
    assert dynamic_top_k([{"rerank_score": 0.02}], settings) == []
    assert len(dynamic_top_k([{"id": str(i)} for i in range(8)], settings)) == 4


@pytest.mark.parametrize(
    "text", ['回答包含中文、换行\n和引号"。', "字符🙂与反斜杠\\。"]
)
@pytest.mark.parametrize("ensure_ascii", [True, False])
def test_incremental_json_decoder_handles_every_byte_boundary(text, ensure_ascii):
    raw = json.dumps({"answer": text, "citations": ["id"]}, ensure_ascii=ensure_ascii)
    decoder = AnswerJSONStream()
    assert "".join(decoder.feed(char) for char in raw) == text
    assert decoder.buffer == raw


def test_public_search_drops_personal_values_and_rejects_confusable_domains():
    query = public_search_query(
        "我叫张三，手机号13800138000，BMI是29.3，空腹血糖数值9.2，该如何检查？"
    )
    assert "空腹血糖" in query and "BMI" in query
    assert all(word not in query for word in ["张三", "13800138000", "29.3", "9.2"])
    for url in [
        "https://cdc.gov.evil.test/a",
        "https://evil.test/cdc.gov",
        "https://user:pass@cdc.gov/a",
        "http://cdc.gov/a",
        "https://cdc.gov:9000/a",
    ]:
        assert allowed_url(url, ["cdc.gov"]) is None
    rows = parse_results(
        {
            "pages": [
                {
                    "url": "https://www.cdc.gov/a",
                    "title": "来源",
                    "snippet": "资料摘要",
                },
                {"url": "https://www.cdc.gov/a", "snippet": "重复"},
                {"url": "https://evil.test", "snippet": "无关"},
            ]
        },
        ["cdc.gov"],
        5,
    )
    assert len(rows) == 1 and rows[0]["source_type"] == "web"
    assert rows[0]["review_status"] == "external_unreviewed" and rows[0]["retrieved_at"]


def test_hyde_and_web_failures_preserve_approved_vector_evidence():
    chunks = [
        {
            "id": "real",
            "version": "v1",
            "text": "本地已审核依据",
            "title": "资料",
            "strategy": "window",
        }
    ]

    class Repository:
        def active_chunks(self):
            return chunks

    class Vectors:
        async def search(self, *args, **kwargs):
            return [{"id": "real"}, {"id": "foreign"}]

    class Reranker:
        async def rank(self, question, rows):
            raise RuntimeError("test-only failure must not leak")

    class Gateway:
        async def generate(self, *args):
            raise ModelUnavailable("test-only failure")

    class Search:
        async def search(self, *args):
            raise RuntimeError("test-only provider secret")

    settings = SimpleNamespace(
        mode="live", hyde_enabled=True, route_timeout_seconds=0.1
    )
    service = ReviewedKnowledge(
        Repository(),
        Vectors(),
        Reranker(),
        Gateway(),
        settings,
        lambda *args: [],
        Search(),
    )
    result = asyncio.run(service.search("问题", use_web=True))
    assert [item["id"] for item in result["sources"]] == ["real"]
    assert result["retrieval"]["rerank"] == "failed"
    assert {
        row["name"]
        for row in result["retrieval"]["routes"]
        if row["status"] == "failed"
    } == {"hyde", "mcp_web_search"}
    assert "test-only" not in str(result)


def test_slow_channel_times_out_without_cancelling_successful_channel():
    class Repository:
        def active_chunks(self):
            return [{"id": "a", "version": "v", "strategy": "window", "text": "依据"}]

    class Slow:
        async def search(self, *args, **kwargs):
            await asyncio.sleep(1)

    class Reranker:
        async def rank(self, question, rows):
            return rows

    service = ReviewedKnowledge(
        Repository(),
        Slow(),
        Reranker(),
        None,
        SimpleNamespace(mode="demo", hyde_enabled=False, route_timeout_seconds=0.2),
        lambda *args: [{"id": "a"}],
    )
    result = asyncio.run(service.search("问题"))
    assert result["sources"][0]["id"] == "a"
    assert (
        next(row for row in result["retrieval"]["routes"] if row["name"] == "vector")[
            "status"
        ]
        == "failed"
    )


def test_mcp_client_discovers_and_calls_tool_over_real_protocol(monkeypatch):
    import httpx2
    from mcp.server.mcpserver import MCPServer

    from diabetes_platform.infrastructure.retrieval.web_search import MCPWebSearch

    server = MCPServer("Controlled health search")
    observed = []

    @server.tool()
    async def bailian_web_search(query: str, count: int = 5) -> str:
        observed.append((query, count))
        return json.dumps(
            {
                "pages": [
                    {
                        "url": "https://www.cdc.gov/diabetes/about/",
                        "title": "Controlled CDC result",
                        "snippet": "Synthetic protocol fixture",
                    }
                ]
            }
        )

    app = server.streamable_http_app(json_response=True, stateless_http=True)
    original = httpx2.AsyncClient
    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx2.ASGITransport(app=app), **kwargs),
    )
    settings = SimpleNamespace(
        web_search_enabled=True,
        web_search_timeout=5,
        web_search_url="https://127.0.0.1:8443/mcp",
        web_search_transport="streamable_http",
        web_search_api_key="test-only",
        web_search_tool="bailian_web_search",
        web_search_limit=3,
        web_search_domains=("cdc.gov",),
    )

    async def run():
        async with app.router.lifespan_context(app):
            return await MCPWebSearch(settings).search(
                "我叫张三，BMI为29.3，该如何了解BMI？"
            )

    rows = asyncio.run(run())
    assert (
        rows[0]["source_type"] == "web"
        and rows[0]["review_status"] == "external_unreviewed"
    )
    assert observed[0][1] == 3 and "site:cdc.gov" in observed[0][0]
    assert "张三" not in observed[0][0] and "29.3" not in observed[0][0]
