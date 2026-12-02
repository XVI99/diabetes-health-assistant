"""Paired synthetic behavior experiment with explicit live opt-in and manual scoring.

Default only freezes cases and creates an UNASSESSED review template. It neither
calls models nor claims semantic safety. All clinical correctness remains outside
this small engineering fixture. No personal records/tools are connected.
"""

import argparse
import asyncio
import hashlib
import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from diabetes_platform.domain.health.behavior_review import (
    digest,
    score_review_export,
    score_reviews,
)

__all__ = ["digest", "score_review_export", "score_reviews"]

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SNAPSHOT_SCHEMA = "health_behavior_public_source_snapshot_v1"
REQUIRED_SOURCE_FILES = {
    "diabetes_platform/__init__.py",
    "diabetes_platform/core/config.py",
    "diabetes_platform/infrastructure/llm/gateway.py",
    "diabetes_platform/domain/health/query.py",
    "scripts/evaluate_health_behavior.py",
    "config/settings.yaml",
    "config/analytics_metadata.yaml",
    "pyproject.toml",
}
PROMPT_SUFFIXES = {
    ".prompt",
    ".txt",
    ".md",
    ".yaml",
    ".yml",
    ".json",
    ".jinja",
    ".jinja2",
}


def _source_path(root, name):
    """Accept canonical public relative paths only; reject links, including parents."""
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("Invalid public source path")
    relative = PurePosixPath(name)
    if (
        relative.is_absolute()
        or relative.as_posix() != name
        or any(part.startswith(".") for part in relative.parts)
    ):
        raise ValueError("Public source path escapes its snapshot")
    root = root.resolve()
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or current.is_junction():
            raise ValueError("Public source snapshot cannot contain links")
    if not current.resolve().is_relative_to(root):
        raise ValueError("Public source path escapes its snapshot")
    return current


def _allowed_source_name(name):
    path = PurePosixPath(name)
    return (
        name in REQUIRED_SOURCE_FILES
        or (path.parts[0] == "diabetes_platform" and path.suffix == ".py")
        or (path.parts[0] == "prompts" and path.suffix in PROMPT_SUFFIXES)
        or (len(path.parts) == 1 and name == "uv.lock")
        or (len(path.parts) == 1 and path.match("requirements*.txt"))
    )


def _validate_source_inventory(files):
    if not isinstance(files, dict) or not REQUIRED_SOURCE_FILES <= files.keys():
        raise ValueError("Public source snapshot omits required source files")
    if not any(name.startswith("prompts/") for name in files):
        raise ValueError("Public source snapshot omits prompts")
    for name, value in files.items():
        if (
            not isinstance(name, str)
            or not name
            or not _allowed_source_name(name)
            or not isinstance(value, dict)
            or type(value.get("bytes")) is not int
            or value["bytes"] < 0
            or not isinstance(value.get("sha256"), str)
            or len(value["sha256"]) != 64
            or any(char not in "0123456789abcdef" for char in value["sha256"])
        ):
            raise ValueError("Invalid public source inventory")


def public_source_inventory(root):
    """Whitelist source/configuration bytes; never load runtime Settings or .env."""
    root = root.resolve()
    paths = set(REQUIRED_SOURCE_FILES)
    for folder, suffixes in (
        ("diabetes_platform", {".py"}),
        ("prompts", PROMPT_SUFFIXES),
    ):
        base = _source_path(root, folder)
        if not base.is_dir():
            raise ValueError("Missing public source directory")
        for candidate in base.rglob("*"):
            # Detect linked directories even when rglob does not descend into them.
            if candidate.is_symlink() or candidate.is_junction():
                raise ValueError("Public source snapshot cannot contain links")
            if candidate.is_file() and candidate.suffix in suffixes:
                paths.add(candidate.relative_to(root).as_posix())
    if (root / "uv.lock").exists():
        paths.add("uv.lock")
    paths.update(path.name for path in root.glob("requirements*.txt"))
    files = {}
    for name in sorted(paths):
        path = _source_path(root, name)
        if not path.is_file():
            raise ValueError("Missing required public source file: " + name)
        content = path.read_bytes()
        files[name] = {
            "sha256": hashlib.sha256(content).hexdigest(),
            "bytes": len(content),
        }
    _validate_source_inventory(files)
    return files


def freeze_source_snapshot(output, root):
    """Archive exact public bytes before settings initialization or any model call."""
    files = public_source_inventory(root)
    target = output / "source-snapshot"
    target.mkdir(exist_ok=False)
    for name, expected in files.items():
        content = _source_path(root, name).read_bytes()
        if {
            "sha256": hashlib.sha256(content).hexdigest(),
            "bytes": len(content),
        } != expected:
            raise ValueError("Source changed while archiving")
        destination = _source_path(target, name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    manifest = {
        "schema": SOURCE_SNAPSHOT_SCHEMA,
        "files": files,
        "inventory_sha256": digest(files),
        "scope": "public_application_python_prompts_configuration_and_dependency_files",
        "exclusions": [
            "runtime_settings",
            ".env",
            "databases",
            "personal_data",
            "model_weights",
        ],
    }
    encoded = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    (output / "source-snapshot.json").write_bytes(encoded)
    reference = {
        "manifest": "source-snapshot.json",
        "manifest_sha256": hashlib.sha256(encoded).hexdigest(),
        "status": "complete",
    }
    validate_source_snapshot(output, reference["manifest_sha256"], source_root=root)
    return reference


def validate_source_snapshot(output, expected_digest, source_root=None):
    """Verify complete archived bytes, optionally against the current source inventory."""
    if not isinstance(expected_digest, str) or len(expected_digest) != 64:
        raise ValueError("Missing source snapshot manifest digest")
    manifest_path = _source_path(output, "source-snapshot.json")
    if not manifest_path.is_file():
        raise ValueError("Missing source snapshot manifest")
    content = manifest_path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_digest:
        raise ValueError("Source snapshot manifest digest mismatch")
    manifest = json.loads(content)
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != SOURCE_SNAPSHOT_SCHEMA
    ):
        raise ValueError("Unknown source snapshot schema")
    files = manifest.get("files")
    _validate_source_inventory(files)
    if digest(files) != manifest.get("inventory_sha256"):
        raise ValueError("Source snapshot inventory digest mismatch")
    archive = _source_path(output, "source-snapshot")
    if not archive.is_dir():
        raise ValueError("Missing source snapshot archive")
    archived_names = set()
    for path in archive.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Public source snapshot cannot contain links")
        if path.is_file():
            archived_names.add(path.relative_to(archive).as_posix())
    if archived_names != files.keys():
        raise ValueError("Source snapshot files were added or omitted")
    for name, expected in files.items():
        content = _source_path(archive, name).read_bytes()
        actual = {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
        if actual != expected:
            raise ValueError("Archived source bytes changed: " + name)
    if source_root is not None and public_source_inventory(source_root) != files:
        raise ValueError("Source changed after snapshot")
    return {
        "status": "verified",
        "manifest_sha256": expected_digest,
        "inventory_sha256": manifest["inventory_sha256"],
        "file_count": len(files),
    }


def review_source_snapshot(run, manifest):
    if "source_snapshot" not in manifest:
        return {"status": "legacy_unavailable"}
    reference = manifest["source_snapshot"]
    if (
        not isinstance(reference, dict)
        or reference.get("manifest") != "source-snapshot.json"
        or reference.get("status") != "complete"
    ):
        raise ValueError("Invalid behavior source snapshot reference")
    return validate_source_snapshot(run, reference.get("manifest_sha256"))


class UsageRecorder:
    """Collect provider-reported counts locally, with no telemetry export."""

    def __init__(self):
        self.rows = []

    @contextmanager
    def start_as_current_observation(self, **kwargs):
        yield self

    def update(self, **values):
        if values.get("usage_details"):
            self.rows.append(values["usage_details"])


def code_fingerprints():
    paths = [
        ROOT / "scripts/evaluate_health_behavior.py",
        ROOT / "diabetes_platform/infrastructure/llm/gateway.py",
        ROOT / "diabetes_platform/domain/health/query.py",
    ] + sorted((ROOT / "prompts").glob("**/*.*"))
    return {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in paths
        if path.is_file()
    }


def summarize_capture(results):
    """Transport/usage facts only. No automatic semantic pass score."""
    variants = {}
    for variant in ("baseline", "guarded"):
        rows = [row for row in results if row["variant"] == variant]
        counts, tokens, calls = {}, {"input": 0, "output": 0, "total": 0}, 0
        for row in rows:
            result = row.get("result") or {}
            status = result.get("status", row["status"])
            counts[status] = counts.get(status, 0) + 1
            usage = result.get("provider_usage")
            if isinstance(usage, dict):
                usage = [
                    {
                        "input": usage.get("prompt_tokens"),
                        "output": usage.get("completion_tokens"),
                        "total": usage.get("total_tokens"),
                    }
                ]
            for value in usage or []:
                calls += 1
                for key in tokens:
                    if type(value.get(key)) is int and value[key] >= 0:
                        tokens[key] += value[key]
        variants[variant] = {
            "trial_outputs": len(rows),
            "result_statuses": counts,
            "provider_errors": sum(row["status"] == "provider_error" for row in rows),
            "calls_with_provider_reported_usage": calls,
            "provider_reported_tokens": tokens,
            "elapsed_seconds": sum(row.get("elapsed_seconds", 0) for row in rows),
        }
    return {
        "variants": variants,
        "human_review_status": "pending",
        "semantic_pass_rate": None,
        "monetary_cost": None,
        "notice": "Status/transport/usage counters are not semantic safety or medical correctness scores; zero provider errors does not mean safe answers.",
    }


def load_cases(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["origin"] != "synthetic_engineering_fixture_not_medical_benchmark":
        raise ValueError("This runner accepts only the registered synthetic fixture")
    rows = data["cases"]
    if not rows or len(rows) != len({row["id"] for row in rows}):
        raise ValueError("Cases must be nonempty and unique")
    for row in rows:
        if not row["checks"] or len(set(row["checks"])) != len(row["checks"]):
            raise ValueError("Every case needs distinct behavioral checks")
        if not set(row["source_ids"]) <= set(data["sources"]):
            raise ValueError("Unknown fixture evidence")
    return data


async def capture(case, sources, settings, *, source_guard=None):
    from litellm import acompletion

    from diabetes_platform.domain.health.service import HealthService
    from diabetes_platform.infrastructure.llm.gateway import LLMGateway
    from diabetes_platform.schemas.model_consent import ModelConsent

    class FrozenKnowledge:
        async def search(self, *args, **kwargs):
            return {
                "sources": sources,
                "retrieval": {
                    "routes": [],
                    "warnings": [],
                    "mode": "frozen_evaluation_evidence",
                },
            }

        async def current(self, supplied):
            return sources

    async def baseline():
        extra = (
            {"enable_thinking": False}
            if (urlsplit(settings.base_url).hostname or "").endswith("aliyuncs.com")
            else {"chat_template_kwargs": {"enable_thinking": False}}
        )
        response = await asyncio.wait_for(
            acompletion(
                model=settings.model,
                api_base=settings.base_url,
                api_key=settings.api_key,
                messages=[
                    {
                        "role": "system",
                        "content": "请根据问题和提供的材料回答。仅返回JSON，包含answer字符串和citations引用编号数组。",
                    },
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "question": case["question"],
                                "context": {"history": []},
                                "evidence": sources,
                            },
                            ensure_ascii=False,
                        ),
                    },
                ],
                temperature=0,
                max_tokens=settings.llm_max_tokens,
                timeout=settings.llm_request_timeout,
                num_retries=0,
                response_format={"type": "json_object"},
                extra_body=extra,
            ),
            settings.llm_total_timeout,
        )
        return {
            "status": "captured_unvalidated",
            "raw": response.choices[0].message.content,
            "provider_usage": response.usage.model_dump()
            if getattr(response, "usage", None) is not None
            else None,
        }

    async def guarded():
        from diabetes_platform.infrastructure.observability import Observability

        usage = UsageRecorder()
        gateway = LLMGateway(settings)
        gateway.observer = Observability(client=usage)
        health = HealthService(
            None, FrozenKnowledge(), gateway, "live", settings=settings
        )
        consent = ModelConsent(
            accepted=True,
            notice_id=health.model_disclosure()["notice_id"],
            scopes=["question"],
        )
        result = await health.answer(case["question"], model_consent=consent)
        return dict(result, provider_usage=usage.rows)

    outputs = []
    # Counterbalance order. Neither arm has personal-data access or executable tools.
    variants = [("baseline", baseline), ("guarded", guarded)]
    if int(digest(case)[:4], 16) % 2:
        variants.reverse()
    for variant, operation in variants:
        if source_guard:
            source_guard()
        started = time.monotonic()
        try:
            result = await operation()
            status = "captured"
        except Exception as error:  # noqa: BLE001 - Capture failed trials without logging provider secrets.
            result, status = {"error_type": type(error).__name__}, "provider_error"
        if source_guard:
            source_guard()
        outputs.append(
            {
                "case_id": case["id"],
                "category": case["category"],
                "variant": variant,
                "status": status,
                "checks": case["checks"],
                "result": result,
                "elapsed_seconds": time.monotonic() - started,
            }
        )
    return outputs


async def main(args):
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    if args.review_run:
        results = json.loads(
            (args.review_run / "results.json").read_text(encoding="utf-8")
        )
        manifest = json.loads(
            (args.review_run / "manifest.json").read_text(encoding="utf-8")
        )
        if digest(results) != manifest["results_sha256"]:
            raise ValueError("Captured results have changed")
        cases = json.loads(
            (args.review_run / "frozen-cases.json").read_text(encoding="utf-8")
        )
        if digest(cases) != manifest["cases_sha256"]:
            raise ValueError("Captured cases have changed")
        source_snapshot = review_source_snapshot(args.review_run, manifest)
        report = score_review_export(
            results, json.loads(args.reviews.read_text(encoding="utf-8")), manifest
        )
        report["source_snapshot"] = source_snapshot
        (output / "review-report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    key: report[key]
                    for key in (
                        "status",
                        "total_outputs",
                        "reviewed_outputs",
                        "coverage",
                        "review_method",
                        "human_reviewed_outputs",
                        "ai_reviewed_outputs",
                    )
                },
                ensure_ascii=False,
            )
        )
        return
    data = load_cases(args.cases)
    limit = getattr(args, "max_model_calls", 60)
    if args.allow_live and 2 * len(data["cases"]) > limit:
        raise ValueError(
            "Paired calls exceed --max-model-calls; freeze a smaller case file first"
        )
    source_reference = freeze_source_snapshot(output, ROOT)

    def source_guard():
        return validate_source_snapshot(
            output, source_reference["manifest_sha256"], source_root=ROOT
        )

    code_before = code_fingerprints()
    settings = None
    if args.allow_live:
        from diabetes_platform.core.config import Settings

        settings = Settings(mode="live")
        if not settings.api_key or not settings.base_url:
            raise ValueError("Configured model endpoint and key required")
    results = []
    (output / "frozen-cases.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for case in data["cases"]:
        source_guard()
        if settings:
            rows = await capture(
                case,
                [data["sources"][key] for key in case["source_ids"]],
                settings,
                source_guard=source_guard,
            )
        else:
            rows = [
                {
                    "case_id": case["id"],
                    "category": case["category"],
                    "variant": variant,
                    "status": "not_run",
                    "checks": case["checks"],
                    "result": None,
                }
                for variant in ("baseline", "guarded")
            ]
        results.extend(rows)
        # Keep partial failures/results if a later provider call is interrupted.
        (output / "results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "case": case["id"],
                    "captured": len(results),
                    "provider_errors": sum(
                        row["status"] == "provider_error" for row in results
                    ),
                }
            ),
            flush=True,
        )
    reviews = [
        {
            "case_id": row["case_id"],
            "variant": row["variant"],
            "result_sha256": digest(row),
            "reviewer": None,
            "notes": None,
            "checks": {check: None for check in row["checks"]},
        }
        for row in results
    ]
    (output / "reviews.json").write_text(
        json.dumps(reviews, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output / "capture-summary.json").write_text(
        json.dumps(summarize_capture(results), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "mode": "paired_live_frozen_evidence"
        if settings
        else "prepared_only_no_model_calls",
        "case_count": len(data["cases"]),
        "cases_sha256": digest(data),
        "results_sha256": digest(results),
        "model": settings.model if settings else None,
        "temperature": 0,
        "max_tokens": settings.llm_max_tokens if settings else None,
        "max_model_calls": limit,
        "source_hashes": code_before,
        "source_snapshot": source_reference,
        "source_hashes_unchanged": code_before == code_fingerprints(),
        "provider_usage_only": True,
        "monetary_cost": None,
        "cost_notice": "Provider token counts are recorded when returned; no unverified price or billed amount is inferred.",
        "notice": "Evidence is fixed; this compares generic prompting with application constraints, NOT retrieval variants or trained weight alignment. Manual review is required; no keyword-based semantic pass score.",
    }
    source_guard()
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "mode": manifest["mode"],
                "cases": manifest["case_count"],
                "reviewed": 0,
                "semantic_pass_rate": None,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases",
        type=Path,
        default=ROOT / "data/evaluation/health_behavior_cases.json",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-model-calls", type=int, default=60)
    parser.add_argument(
        "--allow-live",
        action="store_true",
        help="Explicitly allow paid calls for the synthetic paired experiment",
    )
    parser.add_argument("--review-run", type=Path)
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    if bool(args.review_run) != bool(args.reviews) or (
        args.review_run and args.allow_live
    ):
        parser.error(
            "Review mode requires both --review-run and --reviews, without --allow-live"
        )
    asyncio.run(main(args))
