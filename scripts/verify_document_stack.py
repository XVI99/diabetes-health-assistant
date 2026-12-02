"""HTTP application + real OCR/vision/MinIO/BGE/Qdrant; synthetic isolated data."""

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

import torch
from fastapi.testclient import TestClient
from sqlalchemy import update
from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.infrastructure.database.models import users


def main():
    torch.set_num_threads(2)
    OUT = ROOT / "artifacts/external-integration"
    RUN = OUT / ("pipeline-" + uuid4().hex[:10])
    RUN.mkdir(parents=True)
    settings = Settings(mode="live")
    settings.personal_db = RUN / "personal.sqlite"
    settings.upload_dir = RUN / "uploads"
    settings.analytics_read_url = "sqlite:///" + (RUN / "analytics.sqlite").as_posix()
    settings.analytics_write_url = settings.analytics_read_url
    if not (
        settings.embedding_backend == "bge_m3"
        and settings.mineru_url
        and settings.minio_endpoint
        and settings.qdrant_url
        and settings.vision_model
    ):
        raise SystemExit("请先按第三阶段教程配置并启动真实文档服务。")
    WRITE = {"X-Requested-With": "diabetes-ui"}
    started = time.monotonic()
    report = {"status": "running", "synthetic": True, "run_directory": str(RUN)}

    def checkpoint(stage):
        (OUT / "pipeline-live.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "stage": stage,
                    "elapsed_seconds": round(time.monotonic() - started, 2),
                }
            ),
            flush=True,
        )

    with TestClient(create_app(settings)) as client:
        services = client.app.state.services
        checkpoint("application_started_with_real_bge")
        username = "external_" + uuid4().hex[:10]
        credentials = {"username": username, "password": uuid4().hex + "X9!"}
        assert (
            client.post(
                "/api/auth/register", json=credentials, headers=WRITE
            ).status_code
            == 201
        )
        with services.store.engine.begin() as connection:
            connection.execute(
                update(users)
                .where(users.c.username == username)
                .values(role="admin")
            )
        response = client.post("/api/auth/login", json=credentials, headers=WRITE)
        assert response.status_code == 200
        headers = {**WRITE, "X-CSRF-Token": response.json()["csrf"]}
        scan = (ROOT / "examples/knowledge_import/scanned-guide.pdf").read_bytes()
        response = client.post(
            "/api/knowledge/admin/import",
            data={
                "title": "外部联调合成随访资料TEST-42",
                "category": "followup",
                "strategy": "structured",
                "parser_mode": "structured",
                "source_org": "本机集成验收合成资料",
                "issued_at": "2026-10-23",
                "audience": "软件验收人员",
            },
            files={"file": ("synthetic-diabetes-scan.pdf", scan, "application/pdf")},
            headers=headers,
        )
        assert response.status_code == 202, response.text
        task_id = response.json()["id"]
        report["task_id"] = task_id
        checkpoint("submitted")
        for attempt in range(5):
            client.portal.call(services.ingestion.queue.join)
            task = client.get("/api/knowledge/admin/tasks/" + task_id).json()
            report["task"] = task
            checkpoint("task_" + task["status"])
            if task["status"] == "completed":
                break
            assert task["status"] == "waiting_remote", task
            time.sleep(2)
            resumed = client.post(
                "/api/knowledge/admin/tasks/" + task_id + "/resume", headers=headers
            )
            assert resumed.status_code == 200, resumed.text
        assert task["status"] == "completed", task
        version_id = task["version_id"]
        version = client.get("/api/knowledge/versions/" + version_id).json()
        report["version_id"] = version_id
        report["import_report"] = version["import_report"]
        assert version["status"] == "draft"
        assert all(node["status"] == "completed" for node in task["nodes"])
        assert version["import_report"]["index"]["mode"] == "bge_m3_hybrid"
        assert version["import_report"]["index"]["dimension"] == 1024
        assert version["import_report"]["index"]["indexed"] == len(version["chunks"])
        assert version["import_report"]["quality"]["blockers"] == []
        assert "data:image" not in version["pages"][0]["text"]
        assert "TEST-42" in version["pages"][0]["text"]
        images = [item for item in version["assets"] if item["kind"] == "image"]
        assert images and all(
            item["caption_status"] == "generated" and item["caption"] for item in images
        ), images
        assert any(item["referenced"] for item in images)
        asset_checks = []
        for image in images:
            response = client.get(image["url"])
            assert response.status_code == 200 and len(response.content) > 100
            asset_checks.append(
                {
                    "name": image["name"],
                    "bytes": len(response.content),
                    "sha256": hashlib.sha256(response.content).hexdigest(),
                    "caption": image["caption"],
                    "referenced": image["referenced"],
                }
            )
        for node in task["nodes"]:
            for artifact in node["artifacts"]:
                response = client.get(artifact["url"])
                assert response.status_code == 200
                assert (
                    hashlib.sha256(response.content).hexdigest() == artifact["sha256"]
                )
        before = client.portal.call(services.knowledge.retrieve, "TEST-42 合成随访编号")
        assert all(item["version"] != version_id for item in before)
        assert client.post(
            f"/api/knowledge/admin/versions/{version_id}/publish",
            json={},
            headers=headers,
        ).status_code in {409, 422}
        preview = client.post(
            f"/api/knowledge/admin/versions/{version_id}/preview",
            json={"question": "TEST-42 合成随访编号"},
            headers=headers,
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["mode"] == "bge_m3_hybrid" and data["items"], data
        assert all(item["version"] == version_id for item in data["items"])
        report["preview"] = data
        report["assets"] = asset_checks
        checkpoint("draft_preview_and_minio_artifacts_verified")
        review = {
            key: True
            for key in [
                "source_checked",
                "content_checked",
                "assets_checked",
                "retrieval_checked",
                "warnings_acknowledged",
            ]
        }
        review["note"] = (
            "软件集成验收：人工核对扫描件、OCR文字表格、2张原图和模型描述；图表原图未自动插入正文的提示已核对；仅发布到隔离验收数据库，不作为医学资料。"
        )
        response = client.post(
            f"/api/knowledge/admin/versions/{version_id}/publish",
            json=review,
            headers=headers,
        )
        assert response.status_code == 200, response.text
        after = client.portal.call(
            services.knowledge.retrieve, "TEST-42 合成随访编号是什么"
        )
        assert any(item["version"] == version_id for item in after)
        response = client.post(
            "/api/qa",
            json={
                "model_consent": {"accepted": True, "notice_id": client.get("/api/qa/disclosure").json()["notice_id"], "scopes": ["question"]},
                "question": "这份合成验收资料的随访编号是什么？HbA1c检查结果是否提供？请只根据资料回答。"
            },
        )
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["status"] == "available", answer
        assert "TEST-42" in answer["answer"] and "未提供" in answer["answer"], answer
        chunk_ids = {item["id"] for item in version["chunks"]}
        assert any(item["id"] in chunk_ids for item in answer["evidence"]), answer
        report["answer"] = answer
        report["review"] = review
        report["draft_isolation_verified"] = True
        report["minio_artifact_hashes_verified"] = True
        report["publication_gate_verified"] = True
        report["status"] = "passed"
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        checkpoint("passed")


if __name__ == "__main__":
    main()
