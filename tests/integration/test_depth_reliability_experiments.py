"""Process/network regression: no model keys, developer DB or external services."""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run_script(name, output):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / name), "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads((output / "report.json").read_text(encoding="utf-8"))


def test_real_import_process_death_and_stale_wakeup_leave_one_unpublished_version_per_task(tmp_path):
    output = tmp_path / "ingestion"
    report = run_script("experiment_ingestion_process.py", output)
    assert report["status"] == "passed" and all(report["checks"].values())
    events = report["events"]
    assert events[0]["event"] == "real_child_paused_before_index"
    assert events[1]["event"] == "child_terminated"
    assert events[0]["pid"] == events[1]["pid"]
    assert events[1]["returncode"] != 0
    assert events[2]["status"] == "interrupted"
    # Independently inspect durable state rather than accepting only harness checks.
    with sqlite3.connect(output / "experiment.sqlite") as connection:
        assert connection.execute("SELECT status FROM ingestion_tasks").fetchall() == [("completed",)] * 2
        assert connection.execute("SELECT status FROM knowledge_versions").fetchall() == [("draft",)] * 2
        assert connection.execute("SELECT active_version FROM knowledge_documents").fetchall() == [(None,)] * 2
        assert connection.execute("SELECT attempts FROM knowledge_ingestion_deliveries").fetchall() == [(2,)] * 2


def test_real_http_slow_reader_disconnect_and_error_retract_drafts(tmp_path):
    report = run_script("experiment_sse_http.py", tmp_path / "sse")
    assert report["status"] == "passed" and all(report["checks"].values())
    assert report["server_state"]["slow"]["max_queue_depth"] == 32
    assert report["server_state"]["slow"]["full_queue_wait_count"] > 0
    assert report["events"]["slow"][-1]["event"] == "final"
    disconnected = report["server_state"]["disconnect"]
    assert disconnected["cancelled"] and disconnected["model_stream_closed"]
    assert not disconnected["active"]
    assert "final" not in [event["event"] for event in report["events"]["disconnect"]]
    assert [event["event"] for event in report["events"]["failure"]][-2:] == ["reset", "error"]
