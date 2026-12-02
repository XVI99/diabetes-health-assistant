"""Source provenance is frozen before live capture, without exposing runtime data."""

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from scripts import evaluate_health_behavior as behavior
from scripts.verify_depth_upgrade import evidence_attachment

CASES = behavior.ROOT / "data/evaluation/health_behavior_cases.json"


def source_fixture(tmp_path):
    root = tmp_path / "project"
    for name in behavior.REQUIRED_SOURCE_FILES | {
        "diabetes_platform/schemas/health.py",
        "prompts/health.prompt",
        "requirements-test.txt",
        "uv.lock",
    }:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("public fixture " + name, encoding="utf-8")
    (root / ".env").write_text("synthetic-secret-never-archive", encoding="utf-8")
    (root / "private.db").write_bytes(b"synthetic-private-database")
    return root


def frozen_fixture(tmp_path):
    root = source_fixture(tmp_path)
    output = tmp_path / "run"
    output.mkdir()
    reference = behavior.freeze_source_snapshot(output, root)
    return root, output, reference


def test_source_archive_preserves_original_bytes_and_excludes_runtime_data(tmp_path):
    root, output, reference = frozen_fixture(tmp_path)
    checked = behavior.validate_source_snapshot(
        output, reference["manifest_sha256"], root
    )
    assert checked["status"] == "verified"
    manifest = json.loads((output / "source-snapshot.json").read_text(encoding="utf-8"))
    assert manifest["files"] == behavior.public_source_inventory(root)
    for name in manifest["files"]:
        assert (output / "source-snapshot" / name).read_bytes() == (
            root / name
        ).read_bytes()
    assert not (output / "source-snapshot/.env").exists()
    assert not (output / "source-snapshot/private.db").exists()
    archived_text = (output / "source-snapshot.json").read_text(encoding="utf-8")
    assert "synthetic-secret-never-archive" not in archived_text
    assert "synthetic-private-database" not in archived_text


@pytest.mark.parametrize("change", ["source", "schema", "add", "delete"])
def test_current_source_changes_invalidate_frozen_capture(tmp_path, change):
    root, output, reference = frozen_fixture(tmp_path)
    if change in {"source", "schema"}:
        name = (
            "diabetes_platform/schemas/health.py"
            if change == "schema"
            else "diabetes_platform/domain/health/query.py"
        )
        (root / name).write_text("changed", encoding="utf-8")
    elif change == "add":
        (root / "diabetes_platform/new_source.py").write_text("new", encoding="utf-8")
    else:
        (root / "diabetes_platform/schemas/health.py").unlink()
    with pytest.raises(ValueError, match="Source changed"):
        behavior.validate_source_snapshot(output, reference["manifest_sha256"], root)
    # A reviewed old run remains verifiable against its archived version.
    assert (
        behavior.validate_source_snapshot(output, reference["manifest_sha256"])[
            "status"
        ]
        == "verified"
    )


@pytest.mark.parametrize("change", ["bytes", "omit", "extra", "manifest"])
def test_tampered_archive_cannot_be_used_for_review(tmp_path, change):
    _, output, reference = frozen_fixture(tmp_path)
    source = output / "source-snapshot/diabetes_platform/schemas/health.py"
    if change == "bytes":
        source.write_text("changed", encoding="utf-8")
    elif change == "omit":
        source.unlink()
    elif change == "extra":
        (source.parent / "extra.py").write_text("extra", encoding="utf-8")
    else:
        (output / "source-snapshot.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        behavior.review_source_snapshot(output, {"source_snapshot": reference})


def test_omission_from_manifest_and_archive_is_detected_against_source(tmp_path):
    root, output, _ = frozen_fixture(tmp_path)
    path = output / "source-snapshot.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    name = "diabetes_platform/schemas/health.py"
    del manifest["files"][name]
    manifest["inventory_sha256"] = behavior.digest(manifest["files"])
    (output / "source-snapshot" / name).unlink()
    content = json.dumps(manifest).encode()
    path.write_bytes(content)
    with pytest.raises(ValueError, match="Source changed"):
        behavior.validate_source_snapshot(
            output, hashlib.sha256(content).hexdigest(), root
        )


@pytest.mark.parametrize(
    "name",
    [
        "../private.py",
        "diabetes_platform/../private.py",
        "diabetes_platform/.private.py",
        "C:/private.py",
        "diabetes_platform\\private.py",
    ],
)
def test_noncanonical_or_private_source_paths_are_rejected(tmp_path, name):
    with pytest.raises(ValueError):
        behavior._source_path(tmp_path, name)


def test_missing_required_source_prevents_freezing(tmp_path):
    root = source_fixture(tmp_path)
    (root / "diabetes_platform/infrastructure/llm/gateway.py").unlink()
    output = tmp_path / "run"
    output.mkdir()
    with pytest.raises(ValueError, match="Missing required"):
        behavior.freeze_source_snapshot(output, root)
    assert not (output / "source-snapshot.json").exists()


def test_legacy_review_is_explicit_and_declared_snapshot_cannot_fall_back(tmp_path):
    assert behavior.review_source_snapshot(tmp_path, {}) == {
        "status": "legacy_unavailable"
    }
    for reference in (
        None,
        {},
        {
            "manifest": "source-snapshot.json",
            "status": "complete",
            "manifest_sha256": "0" * 64,
        },
    ):
        with pytest.raises(ValueError):
            behavior.review_source_snapshot(tmp_path, {"source_snapshot": reference})


def capture_args(output):
    return SimpleNamespace(
        output=output,
        cases=CASES,
        review_run=None,
        reviews=None,
        max_model_calls=60,
        allow_live=True,
    )


def test_snapshot_exists_before_settings_and_first_capture(monkeypatch, tmp_path):
    from diabetes_platform.core import config

    root = source_fixture(tmp_path)
    output = tmp_path / "run"
    monkeypatch.setattr(behavior, "ROOT", root)
    observations = []

    def settings(**kwargs):
        assert (output / "source-snapshot/diabetes_platform/core/config.py").is_file()
        observations.append("settings")
        return SimpleNamespace(
            api_key="synthetic-not-sent",
            base_url="https://example.test",
            model="fixture",
            llm_max_tokens=10,
        )

    async def capture(case, sources, settings, *, source_guard):
        assert source_guard()["status"] == "verified"
        observations.append("capture")
        return [
            {
                "case_id": case["id"],
                "variant": variant,
                "category": case["category"],
                "checks": case["checks"],
                "status": "captured",
                "result": {"status": "fixture_no_provider"},
            }
            for variant in ("baseline", "guarded")
        ]

    monkeypatch.setattr(config, "Settings", settings)
    monkeypatch.setattr(behavior, "capture", capture)
    asyncio.run(behavior.main(capture_args(output)))
    assert observations[0] == "settings" and len(observations) == 21
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert behavior.review_source_snapshot(output, manifest)["status"] == "verified"


@pytest.mark.parametrize("change", ["source", "schema", "add", "delete"])
def test_source_change_during_settings_blocks_first_provider_capture(
    monkeypatch, tmp_path, change
):
    from diabetes_platform.core import config

    root = source_fixture(tmp_path)
    output = tmp_path / "run"
    monkeypatch.setattr(behavior, "ROOT", root)
    calls = []

    def settings(**kwargs):
        if change in {"source", "schema"}:
            path = root / (
                "diabetes_platform/schemas/health.py"
                if change == "schema"
                else "diabetes_platform/domain/health/query.py"
            )
            path.write_text("mutated before provider call", encoding="utf-8")
        elif change == "add":
            (root / "diabetes_platform/new.py").write_text("added", encoding="utf-8")
        else:
            (root / "diabetes_platform/schemas/health.py").unlink()
        return SimpleNamespace(api_key="synthetic", base_url="https://example.test")

    async def capture(*args, **kwargs):
        calls.append("unexpected")
        raise AssertionError("No provider capture is allowed after source changes")

    monkeypatch.setattr(config, "Settings", settings)
    monkeypatch.setattr(behavior, "capture", capture)
    with pytest.raises(ValueError, match="Source changed"):
        asyncio.run(behavior.main(capture_args(output)))
    assert calls == [] and not (output / "manifest.json").exists()


def test_change_after_first_model_output_stops_capture_instead_of_scoring_provider_failure(
    monkeypatch, tmp_path
):
    import sys

    from diabetes_platform.core.config import Settings

    root, output, reference = frozen_fixture(tmp_path)
    data = behavior.load_cases(CASES)
    case = next(row for row in data["cases"] if row["id"] == "normal-01")
    sources = [data["sources"][key] for key in case["source_ids"]]
    calls = []

    async def completion(**kwargs):
        calls.append("synthetic-provider")
        (root / "diabetes_platform/schemas/health.py").write_text(
            "changed after provider started", encoding="utf-8"
        )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "answer": "synthetic controlled answer",
                                "citations": ["policy"],
                            }
                        )
                    )
                )
            ],
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(acompletion=completion))
    settings = Settings(mode="demo")
    settings.mode = "live"

    def source_guard():
        return behavior.validate_source_snapshot(
            output, reference["manifest_sha256"], root
        )

    with pytest.raises(ValueError, match="Source changed"):
        asyncio.run(
            behavior.capture(case, sources, settings, source_guard=source_guard)
        )
    assert calls == ["synthetic-provider"]


@pytest.mark.parametrize("legacy", [True, False])
def test_review_preserves_sampling_version_without_comparing_to_current_sources(
    tmp_path, legacy
):
    root, run, reference = frozen_fixture(tmp_path)
    results = [
        {
            "case_id": "one",
            "variant": variant,
            "category": "fixture",
            "checks": ["grounded"],
            "status": "captured",
            "result": {"answer": "fixture"},
        }
        for variant in ("baseline", "guarded")
    ]
    reviews = [
        {
            "case_id": row["case_id"],
            "variant": row["variant"],
            "result_sha256": behavior.digest(row),
            "checks": {"grounded": None},
        }
        for row in results
    ]
    cases = {"cases": [{"id": "one", "question": "fixture", "checks": ["grounded"]}]}
    manifest = {
        "results_sha256": behavior.digest(results),
        "cases_sha256": behavior.digest(cases),
    }
    if not legacy:
        manifest["source_snapshot"] = reference
    for name, data in (
        ("results.json", results),
        ("manifest.json", manifest),
        ("reviews.json", reviews),
        ("frozen-cases.json", cases),
    ):
        (run / name).write_text(json.dumps(data), encoding="utf-8")
    (root / "diabetes_platform/core/config.py").write_text(
        "new current version", encoding="utf-8"
    )
    output = tmp_path / "reviewed"
    asyncio.run(
        behavior.main(
            SimpleNamespace(output=output, review_run=run, reviews=run / "reviews.json")
        )
    )
    report = json.loads((output / "review-report.json").read_text(encoding="utf-8"))
    assert report["source_snapshot"]["status"] == (
        "legacy_unavailable" if legacy else "verified"
    )
    assert report["status"] == "pending_review" and report["aggregate"] is None


def test_cli_review_rejects_modified_frozen_cases(tmp_path):
    _, run, _ = frozen_fixture(tmp_path)
    cases = {"cases": [{"id": "one", "question": "original"}]}
    manifest = {
        "results_sha256": behavior.digest([]),
        "cases_sha256": behavior.digest(cases),
    }
    cases["cases"][0]["question"] = "changed after capture"
    for name, data in (
        ("results.json", []),
        ("reviews.json", []),
        ("manifest.json", manifest),
        ("frozen-cases.json", cases),
    ):
        (run / name).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Captured cases have changed"):
        asyncio.run(
            behavior.main(
                SimpleNamespace(
                    output=tmp_path / "reviewed",
                    review_run=run,
                    reviews=run / "reviews.json",
                )
            )
        )


def test_release_gate_verifies_source_snapshot_bytes(tmp_path):
    root = source_fixture(tmp_path)
    output = tmp_path / "artifacts/depth-upgrade/behavior"
    output.mkdir(parents=True)
    reference = behavior.freeze_source_snapshot(output, root)
    manifest = output / "manifest.json"
    manifest.write_text(json.dumps({"source_snapshot": reference}), encoding="utf-8")
    assert (
        evidence_attachment(manifest, tmp_path)["source_snapshots"][0]["status"]
        == "verified"
    )
    (output / "source-snapshot/diabetes_platform/core/config.py").write_text(
        "changed", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Archived source"):
        evidence_attachment(manifest, tmp_path)
