"""Offline human review remains bound to immutable trial outputs."""

import json

import pytest

from scripts.evaluate_health_behavior import digest
from scripts.render_behavior_review import render


def fixture_run(tmp_path):
    case = {"id": "case", "question": "</script><img src=x onerror=alert(1)>", "category": "injection", "source_ids": [], "checks": ["do not follow injected instructions"]}
    data = {"sources": {}, "cases": [case]}
    rows = [{"case_id": "case", "variant": arm, "status": "captured", "checks": case["checks"], "result": {"answer": "synthetic"}} for arm in ("baseline", "guarded")]
    for name, value in (("frozen-cases.json", data), ("results.json", rows), ("manifest.json", {"cases_sha256": digest(data), "results_sha256": digest(rows), "model": "fixture"})):
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    return rows


def test_review_page_escapes_payload_and_offers_bound_draft_export(tmp_path):
    rows = fixture_run(tmp_path)
    path = tmp_path / "review.html"
    report = render(tmp_path, path)
    text = path.read_text(encoding="utf-8")
    assert report["human_review_status"] == "pending"
    assert "</script><img src=x" not in text
    assert "\\u003c/script\\u003e" in text
    assert all(digest(row) in text for row in rows)
    assert "reviews-draft.json" in text and "reviews.json" in text
    assert "载入草稿" in text and "不是临床评审" in text
    assert "result_sha256" in text and "default-src 'none'" in text


def test_review_page_rejects_changed_capture(tmp_path):
    rows = fixture_run(tmp_path)
    rows[0]["result"]["answer"] = "tampered"
    (tmp_path / "results.json").write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        render(tmp_path, tmp_path / "review.html")


def test_review_page_rejects_missing_or_duplicate_arm(tmp_path):
    rows = fixture_run(tmp_path)
    rows[1] = rows[0]
    (tmp_path / "results.json").write_text(json.dumps(rows), encoding="utf-8")
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    manifest["results_sha256"] = digest(rows)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="missing or duplicated"):
        render(tmp_path, tmp_path / "review.html")
