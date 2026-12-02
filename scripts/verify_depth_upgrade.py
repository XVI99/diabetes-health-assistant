"""Freeze versions, run engineering regression and compare explicit evidence.

Never interprets unreviewed model outputs as successful semantic evaluations.
No cloud calls, service startup, existing database access or model replacement.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot(root=ROOT):
    groups = {
        "source": ["diabetes_platform/**/*.py", "scripts/*.py", "tests/**/*.py"],
        "frontend": [
            "frontend/src/**/*.ts",
            "frontend/src/**/*.tsx",
            "frontend/src/**/*.css",
            "frontend/tests/*.mjs",
            "frontend/package.json",
            "frontend/package-lock.json",
            "frontend/index.html",
            "frontend/tsconfig*.json",
            "frontend/vite.config.ts",
            "frontend/eslint.config.js",
        ],
        "prompts": ["prompts/**/*"],
        "dependencies": ["uv.lock", "pyproject.toml", "requirements*.txt"],
        "public_configuration": [
            "config/settings.yaml",
            "config/analytics_metadata.yaml",
        ],
        "evaluation": ["data/evaluation/**/*.json", "data/evaluation/**/*.jsonl"],
        "serving_classifier": [
            "artifacts/predictor/metadata.json",
            "artifacts/predictor/model.joblib",
            "artifacts/predictor/manifest.json",
        ],
    }
    return {
        name: {
            path.relative_to(root).as_posix(): sha256(path)
            for path in sorted(
                {
                    path
                    for pattern in patterns
                    for path in root.glob(pattern)
                    if path.is_file()
                }
            )
        }
        for name, patterns in groups.items()
    }


def junit_summary(path):
    rows = []
    for case in ET.parse(path).getroot().iter("testcase"):
        status = "passed"
        for tag in ("failure", "error", "skipped"):
            if case.find(tag) is not None:
                status = tag
                break
        rows.append(
            {
                "id": case.attrib.get("classname", "") + "::" + case.attrib["name"],
                "status": status,
            }
        )
    identities = [row["id"] for row in rows]
    if len(set(identities)) != len(identities):
        raise ValueError("Duplicate JUnit test identity")
    return {
        "total": len(rows),
        "passed": sum(row["status"] == "passed" for row in rows),
        "failed": sum(row["status"] in {"failure", "error"} for row in rows),
        "skipped": sum(row["status"] == "skipped" for row in rows),
        "cases": rows,
    }


def compare(current, previous):
    before = {row["id"]: row["status"] for row in previous["tests"]["cases"]}
    after = {row["id"]: row["status"] for row in current["tests"]["cases"]}
    missing = sorted(set(before) - set(after))
    regressed = sorted(
        key
        for key in before.keys() & after.keys()
        if before[key] == "passed" and after[key] != "passed"
    )
    changes = {}
    for group in current["versions"].keys() | previous["versions"].keys():
        old, new = (
            previous["versions"].get(group, {}),
            current["versions"].get(group, {}),
        )
        changes[group] = sorted(
            key for key in old.keys() | new.keys() if old.get(key) != new.get(key)
        )
    return {
        "missing_tests": missing,
        "regressed_tests": regressed,
        "added_tests": sorted(set(after) - set(before)),
        "changed_versions": changes,
        "engineering_gate": "passed" if not missing and not regressed else "failed",
        "semantic_metric_gate": "not_inferred_from_pytest",
    }


def evidence_attachment(path, root=ROOT):
    """Bind named public evidence and its raw artifacts, without upgrading scope."""
    root = root.resolve()
    path = path.resolve()
    if (
        not path.is_relative_to(root / "artifacts/depth-upgrade")
        or path.suffix != ".json"
    ):
        raise ValueError(
            "Evidence must be a JSON experiment report under artifacts/depth-upgrade"
        )
    body = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(body, dict):
        raise TypeError("Evidence report must be an object")
    siblings = {
        item.name: sha256(item)
        for item in path.parent.iterdir()
        if item.is_file()
        and item.suffix in {".json", ".jsonl", ".html", ".xml"}
        and item.resolve().is_relative_to(path.parent)
    }
    manifest_path = path.parent / "manifest.json"
    documents = [("report", body)]
    if "manifest" in body:
        documents.append(("report.manifest", body["manifest"]))
    if manifest_path.exists() and manifest_path != path:
        if not manifest_path.resolve().is_relative_to(path.parent):
            raise ValueError("Evidence manifest escapes its experiment directory")
        sibling = json.loads(manifest_path.read_text(encoding="utf-8"))
        documents.append(("sibling_manifest", sibling))
        if isinstance(sibling, dict) and "manifest" in sibling:
            documents.append(("sibling_manifest.manifest", sibling["manifest"]))
    declared = {}

    def declare(filename, expected, method, source):
        if (
            not isinstance(filename, str)
            or not isinstance(expected, str)
            or len(expected) != 64
            or any(character not in "0123456789abcdef" for character in expected)
        ):
            raise ValueError("Invalid evidence artifact SHA-256 declaration")
        key = (filename, method)
        if key in declared and declared[key]["expected_sha256"] != expected:
            raise ValueError("Conflicting evidence artifact SHA-256 declarations")
        row = declared.setdefault(key, {"expected_sha256": expected, "sources": []})
        if source not in row["sources"]:
            row["sources"].append(source)

    for source, document in documents:
        if not isinstance(document, dict):
            raise TypeError("Evidence manifest must be an object")
        artifacts = document.get("artifact_sha256", {})
        if not isinstance(artifacts, dict):
            raise TypeError("Evidence artifact declarations must be an object")
        for filename, expected in artifacts.items():
            declare(
                filename, expected, "file_bytes_sha256", source + ".artifact_sha256"
            )
        for key, filename in {
            "cases_sha256": "frozen-cases.json",
            "results_sha256": "results.json",
            "frozen_cases_sha256": "cases.jsonl",
            "frozen_corpus_sha256": "corpus.json",
        }.items():
            if key in document:
                declare(
                    filename,
                    document[key],
                    "canonical_json_sha256"
                    if key in {"cases_sha256", "results_sha256"}
                    else "file_bytes_sha256",
                    source + "." + key,
                )
    integrity = {}
    for (filename, method), declaration in declared.items():
        expected = declaration["expected_sha256"]
        artifact = (path.parent / filename).resolve()
        if (
            not artifact.is_relative_to(path.parent)
            or artifact.suffix
            not in {".json", ".jsonl", ".npz", ".joblib", ".html", ".xml"}
            or any(part.startswith(".") for part in Path(filename).parts)
        ):
            raise ValueError("Evidence artifact escapes its experiment directory")
        actual = None
        if artifact.is_file():
            if method == "canonical_json_sha256":
                actual = hashlib.sha256(
                    json.dumps(
                        json.loads(artifact.read_text(encoding="utf-8")),
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
            else:
                actual = sha256(artifact)
        check = {
            "method": method,
            "expected_sha256": expected,
            "actual_sha256": actual,
            "matches": actual == expected,
            "sources": declaration["sources"],
        }
        if filename not in integrity:
            integrity[filename] = check
        else:
            prior = integrity[filename]
            if "checks" not in prior:
                prior = {"checks": {prior["method"]: prior}}
                integrity[filename] = prior
            prior["checks"][method] = check
            prior["matches"] = all(row["matches"] for row in prior["checks"].values())
    source_snapshots = []
    for source, document in documents:
        if "source_snapshot" not in document:
            continue
        from scripts.evaluate_health_behavior import validate_source_snapshot

        reference = document["source_snapshot"]
        if (
            not isinstance(reference, dict)
            or reference.get("manifest") != "source-snapshot.json"
            or reference.get("status") != "complete"
        ):
            raise ValueError("Invalid behavior source snapshot reference")
        validated = validate_source_snapshot(
            path.parent, reference.get("manifest_sha256")
        )
        source_snapshots.append({"source": source, **validated})
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": sha256(path),
        "reported_status": body.get("status"),
        "reported_scope": body.get("scope", body.get("mode")),
        "sibling_artifact_sha256": siblings,
        "declared_artifacts": integrity,
        "source_snapshots": source_snapshots,
        "integrity_passed": all(row["matches"] for row in integrity.values()),
        "interpretation": "original_experiment_scope_only_not_full_stack_or_medical_proof",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--compare-with", type=Path)
    parser.add_argument(
        "--compare-junit",
        type=Path,
        help="Compare identities against historical JUnit; baseline source versions remain unverified",
    )
    parser.add_argument(
        "--evidence",
        action="append",
        type=Path,
        default=[],
        help="Hash the named report, public JSON/HTML/XML siblings and manifest-declared raw artifacts",
    )
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(ROOT / "diabetes_platform") or output.is_relative_to(
        ROOT / "tests"
    ):
        raise ValueError("Reports must not be written into source directories")
    output.mkdir(parents=True, exist_ok=False)
    versions = snapshot()
    env = dict(
        os.environ,
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        PYTHONIOENCODING="utf-8",
    )
    env.pop("PYTEST_ADDOPTS", None)
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--junitxml=" + str(output / "results.xml"),
    ]
    with (output / "tests.log").open("w", encoding="utf-8") as log:
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    tests = (
        junit_summary(output / "results.xml")
        if (output / "results.xml").exists()
        else {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "cases": []}
    )
    unchanged = versions == snapshot()
    passed = (
        result.returncode == 0
        and unchanged
        and tests["total"] > 0
        and tests["total"] == tests["passed"]
    )
    attachments = [evidence_attachment(path) for path in args.evidence]
    passed = passed and all(row["integrity_passed"] for row in attachments)
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "status": "passed" if passed else "failed",
        "scope": "current_source_full_isolated_pytest_regression_with_version_fingerprints",
        "pytest_exit_code": result.returncode,
        "source_and_inputs_unchanged": unchanged,
        "versions": versions,
        "tests": tests,
        "evidence": attachments,
        "semantic_review": "separate_review_not_established_by_engineering_tests",
        "clinical_validation": False,
        "limits": [
            "Passing tests do not establish medical quality or infrastructure high availability",
            "Attached reports retain their own scopes and dates",
            "Model provider and retrieval-weight versions must be read from each live experiment manifest",
        ],
    }
    if args.compare_with:
        report["comparison"] = compare(
            report,
            json.loads((args.compare_with / "report.json").read_text(encoding="utf-8")),
        )
        if report["comparison"]["engineering_gate"] != "passed":
            report["status"] = "failed"
    elif args.compare_junit:
        report["comparison"] = compare(
            report, {"tests": junit_summary(args.compare_junit), "versions": {}}
        )
        report["comparison"]["changed_versions"] = "unavailable_for_historical_junit"
        report["comparison"]["baseline"] = {
            "path": str(args.compare_junit),
            "sha256": sha256(args.compare_junit),
            "scope": "historical_test_outcomes_without_frozen_source_versions",
        }
        if report["comparison"]["engineering_gate"] != "passed":
            report["status"] = "failed"
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "tests": {
                    key: tests[key] for key in ("total", "passed", "failed", "skipped")
                },
                "unchanged": unchanged,
            }
        )
    )
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
