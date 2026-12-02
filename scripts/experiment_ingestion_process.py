"""Kill a real import subprocess and recover its SQLite lease on isolated data.

Uses the real Markdown import graph/runner and local blob storage, with an explicit
pause injected before index writes. No broker, remote model, MinIO or remote Qdrant
is contacted. The lease is shortened only inside the experiment subprocess.
"""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._experiment_processes import stop_process_tree


def isolation(root):
    return {
        "APP_CONFIG_FILE": "", "LLM_MODE": "demo", "LLM_API_KEY": "",
        "EMBEDDING_BACKEND": "api", "EMBEDDING_MODEL": "",
        "BGE_M3_MODEL_DIR": "", "VISION_MODEL": "", "QDRANT_URL": "",
        "MINERU_URL": "", "MINIO_ENDPOINT": "", "RERANKER_MODEL": "",
        "LANGFUSE_ENABLED": "0", "INGESTION_BACKEND": "local",
        "INGESTION_BROKER_URL": "", "GRAPH_RAG_ENABLED": "0",
        "WEB_SEARCH_ENABLED": "0", "HYDE_ENABLED": "0",
        "PERSONAL_DB": str(root / "experiment.sqlite"),
        "UPLOAD_DIR": str(root / "blobs"), "APP_LOG_DIR": str(root / "logs"),
    }


def settings_for(root):
    from diabetes_platform.core.config import Settings

    settings = Settings(mode="demo", env_file=False)
    # Exercise independent-worker execution without constructing a broker publisher.
    settings.ingestion_backend = "celery"
    return settings


def write_json(path, value):
    with path.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())


def worker(root, task_id, pause, lease):
    with patch.dict(os.environ, isolation(root)):
        from diabetes_platform.domain.knowledge.import_process.graph import (
            ImportWorkflow,
        )
        from diabetes_platform.infrastructure.database import ingestion_delivery
        from diabetes_platform.infrastructure.tasks.runner import process_document

        ingestion_delivery.LEASE_SECONDS = lease
        if pause:
            original = ImportWorkflow.run_node

            async def paused(self, node, state):
                if node == "index":
                    write_json(root / ("paused-" + task_id + ".json"), {
                        "pid": os.getpid(), "node": node,
                        "task_id": task_id, "time": time.time(),
                    })
                    while not (root / ("continue-" + task_id + ".json")).exists():
                        await asyncio.sleep(0.05)
                return await original(self, node, state)

            ImportWorkflow.run_node = paused
        asyncio.run(process_document(task_id, settings_for(root)))


def wait_file(path, process, seconds=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        if process.poll() is not None:
            raise RuntimeError(f"Experiment child exited with {process.returncode}")
        time.sleep(0.03)
    raise TimeoutError("Experiment child did not reach the requested boundary")


def run_experiment(output, *, lease_seconds=4):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    events, checks = [], {}
    process = None
    with patch.dict(os.environ, isolation(output)):
        from sqlalchemy import select

        from diabetes_platform.domain.knowledge.ingestion import IngestionService
        from diabetes_platform.infrastructure.database.ingestion_delivery import (
            LEASE_SECONDS,
            ingestion_deliveries,
        )
        from diabetes_platform.infrastructure.database.knowledge import (
            KnowledgeRepository,
        )
        from diabetes_platform.infrastructure.database.personal import PersonalStore
        from diabetes_platform.infrastructure.documents.blobs import BlobStore

        store = PersonalStore(output / "experiment.sqlite")
        repo = KnowledgeRepository(store.engine)
        owner = store.register("synthetic-process-owner", "not-a-login-secret")["id"]
        settings = settings_for(output)
        # Submission is queued locally; the child later executes the actual runner.
        settings.ingestion_backend = "local"
        submitter = IngestionService(
            repo, None, BlobStore(settings), None, None, LookupError, settings=settings
        )
        task = asyncio.run(submitter.submit(
            owner, "合成进程恢复资料", "fixture.md",
            ("# 糖尿病健康教育\n\n合成工程测试资料，仅用于验证导入与恢复，不提供医学建议。\n" * 8).encode(),
            "https://example.test/process-fixture", "structured", source_org="合成测试机构",
        ))
        task_id = task["id"]
        env = dict(os.environ, **isolation(output), PYTHONIOENCODING="utf-8")
        command = [sys.executable, str(Path(__file__).resolve()), "--worker", task_id,
                   "--output", str(output), "--lease-seconds", str(lease_seconds)]
        log = (output / "child.log").open("w", encoding="utf-8")
        try:
            process = subprocess.Popen(command + ["--pause"], cwd=ROOT, env=env,
                                       stdout=log, stderr=subprocess.STDOUT)
            paused = wait_file(output / ("paused-" + task_id + ".json"), process)
            events.append({"event": "real_child_paused_before_index", **paused})
            with store.engine.connect() as connection:
                delivery = dict(connection.execute(select(ingestion_deliveries).where(
                    ingestion_deliveries.c.task_id == task_id
                )).mappings().one())
            checks["other_delivery_cannot_acquire_active_task"] = repo.acquire_delivery(task_id) is None
            checks["active_lease_not_recovered"] = repo.recover_expired_deliveries() == 0
            checks["intermediate_artifacts_committed_before_kill"] = sum(
                node["status"] == "completed" for node in repo.task(task_id)["nodes"]
            ) >= 6
            stopped = stop_process_tree(process, expected_pid=paused["pid"])
            events.append({"event": "child_terminated", "pid": paused["pid"],
                           "launcher_pid": process.pid, "terminated_pids": stopped["pids"],
                           "returncode": stopped["expected_exit_code"], "time": time.time()})
            checks["actual_worker_process_was_killed"] = paused["pid"] in stopped["pids"]
            checks["termination_skipped_graceful_release"] = repo.task(task_id)["status"] == "running"
            # Wait for an actual wall-clock expiry; production's 1200s is not changed.
            deadline = delivery["lease_until"] + 0.1
            while time.time() < deadline:
                time.sleep(min(0.05, deadline - time.time()))
            checks["expired_lease_recovered_once"] = repo.recover_expired_deliveries() == 1
            checks["recovery_requires_explicit_resume"] = (
                repo.task(task_id)["status"] == "interrupted"
                and task_id not in repo.delivery_candidates()
            )
            checks["recovery_is_idempotent"] = repo.recover_expired_deliveries() == 0
            events.append({"event": "expired_lease_recovered", "status": repo.task(task_id)["status"],
                           "time": time.time()})
            repo.claim_resume(task_id, None)
            resumed = subprocess.run(command, cwd=ROOT, env=env, stdout=log,
                                     stderr=subprocess.STDOUT, timeout=50, check=False)
            checks["resumed_child_exited_successfully"] = resumed.returncode == 0
            completed = repo.task(task_id)
            checks["actual_import_completed"] = completed["status"] == "completed"
            version = repo.version(completed["version_id"])
            checks["draft_has_chunks_and_remains_unpublished"] = (
                version["status"] == "draft" and bool(version["chunks"]) and not repo.active_chunks()
            )
            before = [(row["node"], row["attempt"]) for row in completed["nodes"]]
            replay = subprocess.run(command, cwd=ROOT, env=env, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=35, check=False)
            after = [(row["node"], row["attempt"]) for row in repo.task(task_id)["nodes"]]
            checks["completed_delivery_replay_does_not_repeat_nodes"] = replay.returncode == 0 and before == after
            events.append({"event": "resumed_import_and_duplicate_replay_finished",
                           "status": repo.task(task_id)["status"], "time": time.time()})

            # Separate failure mode: a suspended old worker survives lease expiry,
            # then wakes after a successor has completed the same task/version.
            stale_task = asyncio.run(submitter.submit(
                owner, "合成旧执行者复苏资料", "stale.md",
                ("# 健康教育\n\n合成租约接管测试资料，不提供医学建议。\n" * 8).encode(),
                "https://example.test/stale-worker-fixture", "structured", source_org="合成测试机构",
            ))["id"]
            stale_command = [sys.executable, str(Path(__file__).resolve()), "--worker", stale_task,
                             "--output", str(output), "--lease-seconds", str(lease_seconds)]
            process = subprocess.Popen(stale_command + ["--pause"], cwd=ROOT, env=env,
                                       stdout=log, stderr=subprocess.STDOUT)
            stale_paused = wait_file(output / ("paused-" + stale_task + ".json"), process)
            with store.engine.connect() as connection:
                stale_lease_until = connection.scalar(select(ingestion_deliveries.c.lease_until).where(
                    ingestion_deliveries.c.task_id == stale_task,
                ))
            while time.time() < stale_lease_until + 0.1:
                time.sleep(0.03)
            checks["living_stale_worker_recovered_after_wall_clock_expiry"] = repo.recover_expired_deliveries() == 1
            repo.claim_resume(stale_task, None)
            successor = subprocess.run(stale_command, cwd=ROOT, env=env, stdout=log,
                                       stderr=subprocess.STDOUT, timeout=50, check=False)
            current = repo.task(stale_task)
            checks["successor_completed_while_old_process_is_still_alive"] = (
                successor.returncode == 0 and current["status"] == "completed" and process.poll() is None
            )
            snapshot = repo.version(current["version_id"])
            current_nodes = current["nodes"]
            write_json(output / ("continue-" + stale_task + ".json"), {"resume_stale_fixture": True})
            process.wait(timeout=35)
            checks["stale_worker_exits_without_overwriting_successor"] = (
                process.returncode == 0 and repo.task(stale_task)["status"] == "completed"
                and repo.task(stale_task)["nodes"] == current_nodes
                and repo.version(current["version_id"]) == snapshot
            )
            checks["both_recovered_versions_remain_unpublished"] = not repo.active_chunks()
            events.append({"event": "old_worker_woke_after_successor_completed", "pid": stale_paused["pid"],
                           "status": repo.task(stale_task)["status"], "time": time.time()})
        finally:
            if process is not None and process.poll() is None:
                stop_process_tree(process)
            log.close()
            store.close()
    source_files = ["scripts/experiment_ingestion_process.py", "scripts/_experiment_processes.py",
                    "diabetes_platform/infrastructure/tasks/runner.py",
                    "diabetes_platform/infrastructure/database/ingestion_delivery.py",
                    "diabetes_platform/domain/knowledge/ingestion.py"]
    report = {
        "status": "passed" if checks and all(checks.values()) else "failed",
        "scope": "real_subprocess_termination_sqlite_lease_actual_markdown_import_local_blobs_lexical",
        "production_lease_seconds": LEASE_SECONDS,
        "experiment_lease_seconds": lease_seconds,
        "clock": "real_wall_clock_with_explicitly_shortened_experiment_lease",
        "checks": checks, "events": events,
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in source_files},
        "limits": [
            "No Redis broker or Celery prefork worker was used; child invokes the production per-delivery runner directly.",
            "Markdown fixture uses local blobs and explicit lexical mode; no PDF, remote MinIO, persistent Qdrant or model inference is claimed.",
            "Pause is injected before index writes; experiment does not prove crash consistency at every external side effect.",
            "Lease shortened only in child process; this is not a 1200-second production-duration test.",
        ],
    }
    write_json(output / "report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lease-seconds", type=float, default=4)
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    parser.add_argument("--pause", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 2 <= args.lease_seconds <= 30:
        parser.error("Experiment lease must be between 2 and 30 seconds")
    if args.worker:
        worker(args.output.resolve(), args.worker, args.pause, args.lease_seconds)
        return 0
    report = run_experiment(args.output, lease_seconds=args.lease_seconds)
    print(json.dumps({"status": report["status"], "checks": report["checks"]}, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
