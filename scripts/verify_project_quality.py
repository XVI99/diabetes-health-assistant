"""Run the three project proof tracks locally, preserving test identities and failures."""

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
TRACKS = {
    "evidence_contracts": [
        "tests/unit/test_quality_reports.py",
        "tests/unit/test_question_rewriting.py",
        "tests/unit/test_gateway.py",
        "tests/unit/test_health_query.py",
        "tests/integration/test_evidence_boundaries.py",
        "tests/integration/test_health_query_stream.py",
    ],
    "personal_data_boundaries": [
        "tests/integration/test_model_consent.py",
        "tests/integration/test_private_files.py",
    ],
    "assistant_task_lifecycle": ["tests/integration/test_health_assistant.py"],
}


def read_results(path, *, allow_other=False):
    result = {name: [] for name in TRACKS}
    class_track = {
        Path(filename).with_suffix("").as_posix().replace("/", "."): name
        for name, files in TRACKS.items()
        for filename in files
    }
    document = ET.parse(path).getroot()
    for case in document.iter("testcase"):
        track = class_track.get(case.attrib.get("classname"))
        if track is None:
            if allow_other:
                continue
            raise ValueError("Unmapped test case in proof report")
        status = next(
            (
                label
                for tag, label in (
                    ("failure", "failed"),
                    ("error", "error"),
                    ("skipped", "skipped"),
                )
                if case.find(tag) is not None
            ),
            "passed",
        )
        result[track].append(
            {
                "test": case.attrib["classname"] + "::" + case.attrib["name"],
                "status": status,
                "seconds": float(case.attrib.get("time", 0)),
            }
        )
    return {
        name: {
            "total": len(rows),
            "passed": sum(row["status"] == "passed" for row in rows),
            "failed": sum(row["status"] in {"failed", "error"} for row in rows),
            "skipped": sum(row["status"] == "skipped" for row in rows),
            "cases": rows,
        }
        for name, rows in result.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New run directory; never overwrite previous proof",
    )
    parser.add_argument("--retrieval-run", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    tests = [filename for files in TRACKS.values() for filename in files]
    source_paths = sorted(
        set((ROOT / "diabetes_platform").rglob("*.py"))
        | set((ROOT / "scripts").glob("*.py"))
        | {ROOT / filename for filename in tests}
        | set((ROOT / "data/evaluation").glob("*.json"))
    )

    def source_hashes():
        return {
            path.relative_to(ROOT).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in source_paths
        }

    before = source_hashes()
    env = dict(
        os.environ,
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        PYTHONIOENCODING="utf-8",
    )
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        *tests,
        "--junitxml=" + str(output / "results.xml"),
    ]
    print("Running isolated evidence, privacy and task-lifecycle checks...", flush=True)
    with (output / "tests.log").open("w", encoding="utf-8") as log:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    tracks = (
        read_results(output / "results.xml")
        if (output / "results.xml").exists()
        else {}
    )
    passed = (
        completed.returncode == 0
        and before == source_hashes()
        and set(tracks) == set(TRACKS)
        and all(
            row["total"] and row["total"] == row["passed"] for row in tracks.values()
        )
    )
    report = {
        "created_at": datetime.now(UTC).isoformat(),
        "mode": "isolated_contract_and_fault_injection_tests",
        "status": "passed" if passed else "failed",
        "pytest_exit_code": completed.returncode,
        "source_hashes_unchanged": before == source_hashes(),
        "source_sha256_before_execution": before,
        "tracks": tracks,
        "test_source_sha256": {
            filename: hashlib.sha256((ROOT / filename).read_bytes()).hexdigest()
            for filename in tests
        },
        "limits": [
            "Controlled model outputs are not real model safety/medical quality scores",
            "No cloud inference or infrastructure deployment",
            "No general Agent task-success rate inferred from test pass counts",
        ],
    }
    if args.retrieval_run:
        from scripts.analyze_retrieval_experiment import analyze

        try:
            retrieval = analyze(args.retrieval_run.resolve())
            (output / "retrieval-analysis.json").write_text(
                json.dumps(retrieval, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            report["retrieval_reanalysis"] = {
                "status": "verified_historical_results",
                "path": "retrieval-analysis.json",
                "questions": retrieval["questions"],
                "aggregate": retrieval["aggregate"],
            }
        except (OSError, ValueError, KeyError, TypeError) as error:
            report["retrieval_reanalysis"] = {
                "status": "failed",
                "error_type": type(error).__name__,
            }
            report["status"] = "failed"
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "tracks": {
                    name: {
                        key: row[key]
                        for key in ("total", "passed", "failed", "skipped")
                    }
                    for name, row in tracks.items()
                },
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
