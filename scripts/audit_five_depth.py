"""Audit implementation diffs, experiment provenance and test reports without secrets."""

import argparse
import ast
import difflib
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.experiment_retrieval_language import digest, write_json

ROOT = Path(__file__).resolve().parents[1]


def junit(path):
    root = ET.parse(path).getroot()
    cases = root.findall(".//testcase")
    return {
        "file": str(path.relative_to(ROOT)),
        "sha256": digest(path),
        "cases": len(cases),
        "failed": sum(c.find("failure") is not None for c in cases),
        "errors": sum(c.find("error") is not None for c in cases),
        "skipped": sum(c.find("skipped") is not None for c in cases),
    }


def latest_test_outcomes(paths):
    latest, failed_once = {}, set()
    for path in paths:  # Chronological full run, then affected-module rerun.
        for case in ET.parse(path).getroot().findall(".//testcase"):
            key = case.attrib.get("classname", "") + "::" + case.attrib["name"]
            state = (
                "failed"
                if case.find("failure") is not None or case.find("error") is not None
                else "skipped"
                if case.find("skipped") is not None
                else "passed"
            )
            latest[key] = state
            if state == "failed":
                failed_once.add(key)
    return {
        "scope": "full_suite_plus_latest_affected_module_rerun_not_a_single_clean_run",
        "unique_cases": len(latest),
        "passed": sum(state == "passed" for state in latest.values()),
        "skipped": sum(state == "skipped" for state in latest.values()),
        "remaining_failures": [
            key for key, state in latest.items() if state == "failed"
        ],
        "resolved_initial_failures": [
            key for key in sorted(failed_once) if latest[key] == "passed"
        ],
        "rule": "later XML replaces matching case only; unrerun failures cannot disappear",
    }


def run(directory, test_reports):
    before = json.loads(
        (directory / "before-manifest.json").read_text(encoding="utf-8")
    )
    baseline_intact = all(
        digest(directory / "before" / name) == sha for name, sha in before.items()
    )
    if not baseline_intact:
        raise ValueError("Frozen before source changed")
    files = {}
    for parent in ("diabetes_platform", "scripts", "tests", "config", "prompts"):
        for path in (ROOT / parent).rglob("*"):
            if path.is_file() and path.suffix in {
                ".py",
                ".yaml",
                ".yml",
                ".json",
                ".txt",
            }:
                files[path.relative_to(ROOT).as_posix()] = digest(path)
    differences, changed, added = [], [], []
    for name in sorted(files):
        if files[name] == before.get(name):
            continue
        if name in before:
            changed.append(name)
            previous = (
                (directory / "before" / name)
                .read_text(encoding="utf-8")
                .splitlines(True)
            )
        else:
            added.append(name)
            previous = []
        current = (ROOT / name).read_text(encoding="utf-8").splitlines(True)
        differences.extend(
            difflib.unified_diff(
                previous, current, fromfile="before/" + name, tofile="after/" + name
            )
        )
        if name.endswith(".py"):
            ast.parse("".join(current), filename=name)
    (directory / "changes.diff").write_text("".join(differences), encoding="utf-8")
    write_json(directory / "after-manifest.json", files)
    lint = subprocess.run(
        [sys.executable, "-m", "ruff", "check", *[name for name in changed + added if name.endswith(".py")]],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    (directory / "lint-final.log").write_text(lint.stdout + lint.stderr, encoding="utf-8")
    report_names = {
        "retrieval_inference": "retrieval-live/report.json",
        "retrieval_analysis": "retrieval-analysis/report.json",
        "engineering": "engineering-constraints-final/report.json",
        "tool_faults": "tool-faults-final/report.json",
        "live_context": "context-live-auditable/report.json",
        "live_memory": "memory-live/report.json",
    }
    reports = {
        key: json.loads((directory / name).read_text(encoding="utf-8"))
        for key, name in report_names.items()
    }
    tests = [junit(ROOT / name) for name in test_reports]
    latest_tests = latest_test_outcomes([ROOT / name for name in test_reports])
    context_matches = digest(
        directory / "engineering-constraints-final/context.json"
    ) == digest(directory / "engineering-qwen-v2/context.json")
    checks = {
        "changed_python_lint_passed": lint.returncode == 0,
        "frozen_baseline_unchanged": baseline_intact,
        "real_local_retrieval_completed": reports["retrieval_inference"]["status"]
        == "passed",
        "retrieval_no_cloud_or_network": reports["retrieval_inference"]["checks"][
            "no_model_service_calls"
        ]
        and reports["retrieval_inference"]["checks"]["no_network_attempts"],
        "engineering_fixtures_unchanged": reports["engineering"]["fixtures_unchanged"],
        "tool_fault_cases_passed": reports["tool_faults"]["status"] == "passed",
        "live_context_input_unchanged": reports["live_context"]["input_unchanged"]
        and context_matches,
        "raw_model_returns_preserved": len(
            raw := [
                json.loads(line)
                for line in (directory / "context-live-auditable/answers.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
        )
        == 24
        and all("raw_output" in row for row in raw),
        "memory_real_outputs_preserved": len(
            json.loads(
                (directory / "memory-live/answers.json").read_text(encoding="utf-8")
            )
        )
        == 9,
        "all_latest_test_outcomes_passed": bool(tests)
        and not latest_tests["remaining_failures"],
        "changed_python_syntax_valid": True,
    }
    report = {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "before_files": len(before),
        "changed_files": changed,
        "added_files": added,
        "source_manifest": "after-manifest.json",
        "review_diff": "changes.diff",
        "tests": tests,
        "latest_test_outcomes": latest_tests,
        "experiments": {
            key: {"file": name, "sha256": digest(directory / name)}
            for key, name in report_names.items()
        },
        "routing_and_rewrite": reports["engineering"]["metrics"],
        "context_model": reports["live_context"]["metrics"],
        "tool_fault_cases": reports["tool_faults"]["cases"],
        "all_real_answer_call_attempts_including_diagnostic_run": (
            reports["live_context"]["actual_model_calls"]
            + json.loads(
                (directory / "context-live/report.json").read_text(encoding="utf-8")
            )["actual_model_calls"]
            + reports["live_memory"]["actual_model_calls"]
        ),
        "excluded_diagnostic_runs": {
            "engineering-qwen-v1": "invalid token count: len(BatchEncoding) counted keys; corrected with return_dict=False",
            "engineering-v1": "conservative byte counter under deliberately tight budget excluded evidence; capacity diagnostic",
            "context-live": "pre-validation baseline raw response not preserved; superseded by auditable run",
        },
        "limits": [
            "Synthetic author-labelled regression checks and source-document retrieval do not establish medical quality",
            "Routing regression labels were inspected during error correction, not an unseen generalization claim",
            "Qwen2.5 reference tokenizer is not asserted to match cloud qwen3.8-flash",
            "Dynamic threshold calibration is dev-only offline replay; production defaults retained",
            "Composite test reports cover the full suite and the latest rewrite delta separately",
        ],
    }
    write_json(directory / "final-audit.json", report)
    print(
        json.dumps(
            {
                "status": report["status"],
                "checks": checks,
                "tests": tests,
                "latest_test_outcomes": latest_tests,
                "changed": len(changed),
                "added": len(added),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if report["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--test-report", action="append", required=True)
    args = parser.parse_args()
    run(args.directory, args.test_report)
