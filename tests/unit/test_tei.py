import asyncio

import httpx
import pytest

from diabetes_platform.core.errors import AppError
from diabetes_platform.infrastructure.retrieval.tei import QUERY_PREFIX, TEIEmbedder


def test_tei_uses_real_contract_query_instruction_and_separate_model_identity():
    seen = []

    def handler(request):
        import json

        if request.url.path == "/info":
            return httpx.Response(200, json={"model_id": "/data/bge-base-zh-v1.5"})
        body = json.loads(request.content)
        assert body["normalize"] is True and body["truncate"] is False
        seen.extend(body["inputs"])
        return httpx.Response(200, json=[[1.0] + [0.0] * 767 for _ in body["inputs"]])

    async def run():
        e = TEIEmbedder("http://tei.test", "tei_base", httpx.MockTransport(handler))
        try:
            assert len((await e.embed(["字段说明"]))[0]) == 768
            assert len(await e.embed_query("社区筛查")) == 768
        finally:
            await e.close()
        assert seen == ["字段说明", QUERY_PREFIX + "社区筛查"]
        large = TEIEmbedder("http://tei.test", "tei_large")
        try:
            assert e.identity != large.identity
        finally:
            await large.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "kind", ["wrong_model", "wrong_dimension", "nonfinite", "wrong_count"]
)
def test_tei_rejects_wrong_model_or_malformed_vectors(kind):
    def handler(request):
        if request.url.path == "/info":
            return httpx.Response(
                200,
                json={
                    "model_id": "other/model"
                    if kind == "wrong_model"
                    else "/data/bge-base-zh-v1.5"
                },
            )
        rows = [[1.0] * (12 if kind == "wrong_dimension" else 768)]
        if kind == "nonfinite":
            rows[0][0] = "nan"
        if kind == "wrong_count":
            rows = []
        return httpx.Response(200, json=rows)

    async def run():
        e = TEIEmbedder("http://tei.test", "tei_base", httpx.MockTransport(handler))
        try:
            with pytest.raises(AppError):
                await e.embed(["合成输入"])
        finally:
            await e.close()

    asyncio.run(run())
