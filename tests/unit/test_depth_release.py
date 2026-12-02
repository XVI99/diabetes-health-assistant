import hashlib
import json

import pytest

from scripts.verify_depth_upgrade import (
    compare,
    evidence_attachment,
    junit_summary,
    snapshot,
)


def test_fingerprint_changes_with_prompt_and_config_but_never_reads_secrets(tmp_path):
    (tmp_path / "prompts").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / ".env").write_text("secret-never-read", encoding="utf-8")
    prompt = tmp_path / "prompts/answer.txt"
    prompt.write_text("version1", encoding="utf-8")
    (tmp_path / "config/settings.yaml").write_text("llm: {}", encoding="utf-8")
    before = snapshot(tmp_path)
    assert "secret-never-read" not in json.dumps(before) and ".env" not in json.dumps(
        before
    )
    prompt.write_text("version2", encoding="utf-8")
    assert before["prompts"] != snapshot(tmp_path)["prompts"]
    (tmp_path / "config/analytics_metadata.yaml").write_text(
        "metrics: {}", encoding="utf-8"
    )
    assert before["public_configuration"] != snapshot(tmp_path)["public_configuration"]


def test_regression_fingerprint_binds_admin_ui_and_client_contracts(tmp_path):
    folder = tmp_path / "frontend/src/components"
    folder.mkdir(parents=True)
    component = folder / "EvaluationPanel.tsx"
    component.write_text("review-ui-v1", encoding="utf-8")
    before = snapshot(tmp_path)
    component.write_text("review-ui-v2", encoding="utf-8")
    assert before["frontend"] != snapshot(tmp_path)["frontend"]
    private = tmp_path / "frontend/.env"
    private.write_text("never-archive-secret", encoding="utf-8")
    assert ".env" not in json.dumps(snapshot(tmp_path)["frontend"])


def test_evidence_binds_raw_outputs_and_rejects_manifest_path_escape(tmp_path):
    run = tmp_path / "artifacts/depth-upgrade/example"
    run.mkdir(parents=True)
    output = run / "results.json"
    output.write_text('{"output": "synthetic"}', encoding="utf-8")
    manifest = run / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "results_sha256": hashlib.sha256(
                    json.dumps(
                        json.loads(output.read_text()),
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
            }
        ),
        encoding="utf-8",
    )
    report = run / "report.json"
    report.write_text('{"status": "pending_review"}', encoding="utf-8")
    bound = evidence_attachment(report, tmp_path)
    assert bound["integrity_passed"] and bound["reported_status"] == "pending_review"
    output.write_text('{"output": "changed"}', encoding="utf-8")
    assert not evidence_attachment(report, tmp_path)["integrity_passed"]
    manifest.write_text(
        json.dumps({"artifact_sha256": {"../private.json": "a" * 64}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="escapes"):
        evidence_attachment(report, tmp_path)


def json_file(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def evidence_run(tmp_path):
    run = tmp_path / "artifacts/depth-upgrade/example"
    run.mkdir(parents=True)
    return run


def test_sibling_manifest_cannot_hide_report_or_embedded_artifacts(tmp_path):
    run = evidence_run(tmp_path)
    first = json_file(run / "first.json", {"value": 1})
    second = json_file(run / "second.json", {"value": 2})
    json_file(run / "manifest.json", {"mode": "fixture"})
    report = run / "report.json"
    json_file(
        report,
        {
            "artifact_sha256": {"first.json": first},
            "manifest": {"artifact_sha256": {"second.json": second}},
        },
    )
    bound = evidence_attachment(report, tmp_path)
    assert bound["integrity_passed"]
    assert set(bound["declared_artifacts"]) == {"first.json", "second.json"}
    json_file(run / "second.json", {"value": "tampered"})
    assert not evidence_attachment(report, tmp_path)["integrity_passed"]
    json_file(run / "second.json", {"value": 2})
    json_file(run / "first.json", {"value": "tampered"})
    assert not evidence_attachment(report, tmp_path)["integrity_passed"]


def test_identical_declarations_deduplicate_but_keep_their_origins(tmp_path):
    run = evidence_run(tmp_path)
    expected = json_file(run / "data.json", {"value": 1})
    declaration = {"artifact_sha256": {"data.json": expected}}
    json_file(run / "manifest.json", declaration)
    report = run / "report.json"
    json_file(report, {**declaration, "manifest": declaration})
    bound = evidence_attachment(report, tmp_path)
    assert bound["integrity_passed"]
    assert len(bound["declared_artifacts"]) == 1
    assert len(bound["declared_artifacts"]["data.json"]["sources"]) == 3


def test_conflicting_hashes_never_silently_replace_each_other(tmp_path):
    run = evidence_run(tmp_path)
    expected = json_file(run / "data.json", {"value": 1})
    json_file(run / "manifest.json", {"artifact_sha256": {"data.json": expected}})
    report = run / "report.json"
    json_file(report, {"artifact_sha256": {"data.json": "0" * 64}})
    with pytest.raises(ValueError, match="Conflicting"):
        evidence_attachment(report, tmp_path)


def test_raw_and_canonical_hashes_are_verified_independently(tmp_path):
    run = evidence_run(tmp_path)
    results = {"text": "中文"}
    raw_digest = json_file(run / "results.json", results)
    canonical_digest = hashlib.sha256(
        json.dumps(results, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    json_file(run / "manifest.json", {"results_sha256": canonical_digest})
    report = run / "report.json"
    json_file(report, {"artifact_sha256": {"results.json": raw_digest}})
    bound = evidence_attachment(report, tmp_path)
    assert bound["integrity_passed"]
    assert len(bound["declared_artifacts"]["results.json"]["checks"]) == 2
    (run / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=4), encoding="utf-8"
    )
    bound = evidence_attachment(report, tmp_path)
    checks = bound["declared_artifacts"]["results.json"]["checks"]
    assert checks["canonical_json_sha256"]["matches"]
    assert not checks["file_bytes_sha256"]["matches"]
    assert not bound["integrity_passed"]
    json_file(report, {})
    assert evidence_attachment(report, tmp_path)["integrity_passed"]


@pytest.mark.parametrize("document", ["report", "embedded", "sibling"])
def test_path_escape_rejected_in_every_declaration_source(tmp_path, document):
    run = evidence_run(tmp_path)
    report = run / "report.json"
    unsafe = {"artifact_sha256": {"../private.json": "0" * 64}}
    json_file(
        report,
        unsafe
        if document == "report"
        else {"manifest": unsafe}
        if document == "embedded"
        else {},
    )
    json_file(run / "manifest.json", unsafe if document == "sibling" else {})
    with pytest.raises(ValueError, match="escapes"):
        evidence_attachment(report, tmp_path)


def test_regression_detects_missing_and_failing_previous_tests():
    previous = {
        "tests": {
            "cases": [{"id": "a", "status": "passed"}, {"id": "b", "status": "passed"}]
        },
        "versions": {"prompts": {"answer": "v1"}},
    }
    current = {
        "tests": {
            "cases": [{"id": "a", "status": "skipped"}, {"id": "c", "status": "passed"}]
        },
        "versions": {"prompts": {"answer": "v2"}},
    }
    result = compare(current, previous)
    assert result["missing_tests"] == ["b"] and result["regressed_tests"] == ["a"]
    assert result["engineering_gate"] == "failed"
    assert result["changed_versions"]["prompts"] == ["answer"]
    assert result["semantic_metric_gate"] == "not_inferred_from_pytest"


def test_junit_skipped_and_failed_do_not_count_as_passes(tmp_path):
    source = tmp_path / "results.xml"
    source.write_text(
        '<testsuite><testcase classname="x" name="a"/><testcase classname="x" name="b"><skipped/></testcase><testcase classname="x" name="c"><failure/></testcase></testsuite>',
        encoding="utf-8",
    )
    result = junit_summary(source)
    assert (result["total"], result["passed"], result["failed"], result["skipped"]) == (
        3,
        1,
        1,
        1,
    )
    source.write_text(
        '<testsuite><testcase name="a"/><testcase name="a"/></testsuite>',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate"):
        junit_summary(source)
