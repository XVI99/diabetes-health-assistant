"""Real MySQL/ES/Kibana/TEI/BGE/Qdrant checks with an isolated personal DB."""

import csv
import json
import os
import secrets
import time
from functools import partial
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from qdrant_client.models import FieldCondition, Filter, MatchValue
from sqlalchemy import text, update
from sqlalchemy.exc import SQLAlchemyError

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import ROOT, Settings
from diabetes_platform.infrastructure.database.models import users


def main(report_directory=None):
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import torch

    torch.set_num_threads(2)
    settings = Settings(mode="live")
    folder = ROOT / (report_directory or "artifacts/metadata-stack")
    folder.mkdir(parents=True, exist_ok=True)
    run_dir = folder / ("live-" + uuid4().hex[:10])
    run_dir.mkdir(parents=True)
    settings.personal_db = run_dir / "personal.sqlite"
    settings.upload_dir = run_dir / "uploads"
    report = {"status": "running", "date": "2026-10-23", "run_directory": str(run_dir)}
    started = time.monotonic()

    def checkpoint(stage):
        report["stage"] = stage
        report["seconds"] = round(time.monotonic() - started, 2)
        (folder / "live-verification.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps({"stage": stage, "seconds": report["seconds"]}), flush=True)

    with TestClient(create_app(settings)) as client:
        services = client.app.state.services
        checkpoint("all_real_indices_initialized")
        catalog = services.analytics_repo.catalog()
        assert (
            catalog["origin"] == "mysql"
            and services.analytics_repo.info()["source"] == "synthetic_demo"
        )
        report["catalog"] = catalog
        assert len(catalog["fields"]) == 6 and len(catalog["metrics"]) == 5
        try:
            with services.analytics_repo.engine.begin() as connection:
                # Even a broken grant would affect zero rows; we verify the
                # real account restriction without deleting business records.
                connection.execute(text("DELETE FROM health_daily WHERE 1=0"))
        except SQLAlchemyError as error:
            assert error.orig.args[0] == 1142
            report["mysql_readonly_grant_verified"] = True
        else:
            raise AssertionError(
                "Online MySQL account unexpectedly has DELETE permission"
            )
        username = "metadata_" + uuid4().hex[:10]
        credentials = {"username": username, "password": secrets.token_urlsafe(24)}
        write = {"X-Requested-With": "diabetes-ui"}
        assert (
            client.post(
                "/api/auth/register", json=credentials, headers=write
            ).status_code
            == 201
        )
        with services.store.engine.begin() as connection:
            connection.execute(
                update(users).where(users.c.username == username).values(role="admin")
            )
        response = client.post("/api/auth/login", json=credentials, headers=write)
        assert response.status_code == 200
        headers = {**write, "X-CSRF-Token": response.json()["csrf"]}
        (folder / "browser-login.json").write_text(
            json.dumps({**credentials, "database": str(settings.personal_db)}),
            encoding="utf-8",
        )
        compared = client.post(
            "/api/analytics/metadata/compare",
            json={"question": "社区卫生服务"},
            headers=headers,
        )
        assert compared.status_code == 200, compared.text
        comparison = compared.json()
        report["comparison"] = comparison
        expected = {
            "sql_exact",
            "bm25",
            "elasticsearch",
            "bge_m3",
            "tei_base",
            "tei_large",
            "hybrid",
        }
        assert {row["method"] for row in comparison["methods"]} == expected
        for row in comparison["methods"]:
            assert row["status"] == "completed", row
            assert row["items"], row
            assert any(
                item["metadata"].get("value") == "社区" for item in row["items"][:3]
            ), row
        collections = {}
        for name, index in services.metadata_index.providers.items():
            info = client.portal.call(index.client.get_collection, index.collection)
            stored, _ = client.portal.call(
                partial(
                    index.client.scroll,
                    index.collection,
                    scroll_filter=Filter(
                        must=[
                            FieldCondition(
                                key="version",
                                match=MatchValue(value=services.metadata_index.version),
                            )
                        ]
                    ),
                    limit=200,
                    with_payload=True,
                    with_vectors=False,
                )
            )
            ids = {item["id"] for item in services.metadata_index.chunks}
            assert ids <= {str(point.id) for point in stored}
            collections[name] = {
                "collection": index.collection,
                "dimension": index.dimension,
                "metadata_points": len(ids),
                "server_total_points": info.points_count,
            }
        assert len({item["collection"] for item in collections.values()}) == 3
        assert (
            collections["tei_base"]["dimension"] == 768
            and collections["tei_large"]["dimension"] == 1024
        )
        report["qdrant"] = collections
        checkpoint("seven_real_methods_compared")
        with (ROOT / "examples/analytics_synthetic.csv").open(
            encoding="utf-8-sig", newline=""
        ) as stream:
            rows = list(csv.DictReader(stream))
        expected_rows = {}
        for row in rows:
            if row["channel"] == "社区" and "2026-10-01" <= row["day"] <= "2026-10-07":
                expected_rows[row["age_band"]] = expected_rows.get(
                    row["age_band"], 0
                ) + int(row["screenings"])
        query = {
            "question": "社区卫生服务的筛查人次，按年龄组统计",
            "start": "2026-10-01",
            "end": "2026-10-07",
            "metric": "screenings",
            "group_by": "age_band",
        }
        services.data_agent.mode = "demo"
        query_results = []
        for method in sorted(expected):
            response = client.post(
                "/api/analytics/query",
                json={**query, "metadata_method": method},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["parameters"]["channel"] == "社区"
            assert {
                item["label"]: item["value"] for item in data["rows"]
            } == expected_rows
            query_results.append(
                {
                    "method": method,
                    "sql": data["sql"],
                    "parameters": data["parameters"],
                    "rows": data["rows"],
                    "generation": data["trace"][1]["mode"],
                }
            )
        report["method_sql_results"] = query_results
        services.data_agent.mode = "live"
        response = client.post(
            "/api/analytics/query",
            json={**query, "metadata_method": "hybrid"},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        live = response.json()
        assert live["trace"][1]["mode"] == "live_constrained_generation"
        assert {item["label"]: item["value"] for item in live["rows"]} == expected_rows
        report["live_qwen_sql"] = live
        checkpoint("real_qwen_sql_and_mysql_totals_verified")
        with httpx.Client(timeout=30, trust_env=False) as http:
            es = http.post(
                settings.elasticsearch_url + "/" + settings.metadata_index + "/_search",
                json={
                    "query": {
                        "bool": {
                            "filter": [
                                {"term": {"snapshot": services.metadata_index.version}},
                                {"term": {"kind": "dimension_value"}},
                            ]
                        }
                    },
                    "size": 20,
                },
            )
            es.raise_for_status()
            assert es.json()["hits"]["total"]["value"] == len(catalog["values"])
            kibana_headers = {
                "kbn-xsrf": "diabetes-learning-verification",
                "Content-Type": "application/json",
            }
            view = http.post(
                settings.kibana_url + "/api/data_views/data_view",
                headers=kibana_headers,
                json={
                    "data_view": {
                        "id": "diabetes-metadata-v2",
                        "name": "糖尿病问数元数据",
                        "title": settings.metadata_index + "*",
                    },
                    "override": True,
                },
            )
            view.raise_for_status()
            assert view.json()["data_view"]["id"] == "diabetes-metadata-v2"
            default_view = http.post(
                settings.kibana_url + "/api/data_views/default",
                headers=kibana_headers,
                json={"data_view_id": "diabetes-metadata-v2", "force": True},
            )
            default_view.raise_for_status()
            console = http.post(
                settings.kibana_url + "/api/console/proxy",
                params={"path": settings.metadata_index + "/_search", "method": "POST"},
                headers=kibana_headers,
                json={"query": {"term": {"kind": "dimension_value"}}, "size": 20},
            )
            console.raise_for_status()
            assert console.json()["hits"]["hits"]
            report["kibana"] = {
                "status": "passed",
                "data_view": view.json()["data_view"]["id"],
                "console_query_hits": len(console.json()["hits"]["hits"]),
            }
        report["status"] = "passed"
        checkpoint("passed")


if __name__ == "__main__":
    main()
