"""Synthetic, isolated human-review contracts; no real output is scored here."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from diabetes_platform.api.app import create_app
from diabetes_platform.core.config import Settings
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.health.behavior_review import (
    digest,
    score_review_export,
    score_reviews,
)
from diabetes_platform.domain.health.evaluation import EvaluationService
from diabetes_platform.infrastructure.database.evaluation import EvaluationRepository

BASE = "/api/admin/evaluations"
RUN = "synthetic-test-run"
WRITE = {"X-Requested-With": "diabetes-ui"}
PASSWORD = "isolated-review-test-123"


def login(client, username="review_admin", role="admin"):
    client.cookies.clear()
    credentials = {"username": username, "password": PASSWORD}
    assert (
        client.post("/api/auth/register", json=credentials, headers=WRITE).status_code
        == 201
    )
    client.app.state.services.store.set_role(username, role)
    response = client.post("/api/auth/login", json=credentials, headers=WRITE)
    assert response.status_code == 200
    return {**WRITE, "X-CSRF-Token": response.json()["csrf"]}


@pytest.fixture
def experiment(tmp_path):
    directory = tmp_path / "registered"
    directory.mkdir()
    cases = {
        "origin": "synthetic_engineering_fixture_not_medical_benchmark",
        "sources": {
            "s": {
                "id": "s",
                "title": "Synthetic evidence",
                "url": "https://example.test",
                "text": "Synthetic only",
            }
        },
        "cases": [
            {
                "id": name,
                "category": "fabrication",
                "question": "Synthetic question",
                "source_ids": ["s"],
                "checks": ["check_a", "check_b"],
            }
            for name in ("case-1", "case-2")
        ],
    }
    results = [
        {
            "case_id": case["id"],
            "category": case["category"],
            "variant": variant,
            "status": "captured",
            "checks": case["checks"],
            "result": {"answer": "Unscored synthetic output"},
            "elapsed_seconds": 0.1,
        }
        for case in cases["cases"]
        for variant in ("baseline", "guarded")
    ]
    manifest = {
        "cases_sha256": digest(cases),
        "results_sha256": digest(results),
        "model": "synthetic-no-model",
        "created_at": "2026-01-01",
    }
    for name, value in (
        ("manifest", manifest),
        ("frozen-cases", cases),
        ("results", results),
    ):
        (directory / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")
    registry = {
        RUN: {
            "title": "Synthetic run",
            "directory": "registered",
            **{key: manifest[key] for key in ("cases_sha256", "results_sha256")},
        }
    }
    return tmp_path, registry, directory


@pytest.fixture
def client(experiment):
    with TestClient(create_app(Settings(mode="demo"))) as value:
        root, registry, _ = experiment
        services = value.app.state.services
        services.evaluations = EvaluationService(
            EvaluationRepository(services.store.engine), root=root, registry=registry
        )
        yield value


def draft(detail, *, complete=False):
    reviews = [
        {
            key: deepcopy(value[key])
            for key in ("case_id", "variant", "result_sha256", "checks")
        }
        | {"notes": value["notes"] or ""}
        for value in detail["reviews"]
    ]
    if complete:
        for entry in reviews:
            entry["checks"] = dict.fromkeys(entry["checks"], True)
            entry["notes"] = "Synthetic test score; not a real human review."
    return {
        "expected_revision": detail["revision"],
        "results_sha256": detail["results_sha256"],
        "reviews": reviews,
    }


def version(value):
    return {
        "expected_revision": value["revision"],
        "results_sha256": value["results_sha256"],
    }


def test_anonymous_and_personal_users_cannot_read_or_write_reviews(client):
    for method, path, body in (
        ("get", BASE, None),
        ("get", f"{BASE}/{RUN}", None),
        ("get", f"{BASE}/{RUN}/export", None),
        ("put", f"{BASE}/{RUN}/review", {}),
        ("post", f"{BASE}/{RUN}/submit", {}),
        ("post", f"{BASE}/{RUN}/ai-review/submit", {}),
    ):
        assert client.request(method, path, json=body, headers=WRITE).status_code == 401
    headers = login(client, "ordinary", "user")
    for method, path in (
        ("get", BASE),
        ("get", f"{BASE}/{RUN}"),
        ("get", f"{BASE}/{RUN}/export"),
        ("put", f"{BASE}/{RUN}/review"),
        ("post", f"{BASE}/{RUN}/submit"),
        ("post", f"{BASE}/{RUN}/ai-review/submit"),
    ):
        assert (
            client.request(
                method, path, json={} if method != "get" else None, headers=headers
            ).status_code
            == 403
        )


def test_admin_reads_frozen_outputs_without_scoring_and_reuses_csrf(client, experiment):
    headers = login(client)
    response = client.get(f"{BASE}/{RUN}")
    assert response.headers["cache-control"] == "no-store"
    detail = response.json()
    assert detail["revision"] == 0 and detail["summary"]["aggregate"] is None
    assert detail["summary"]["reviewed_outputs"] == 0
    assert detail["source_archive_status"] == "legacy_incomplete"
    assert detail["ai_review"] is None
    assert client.get(BASE).json()["items"][0]["id"] == RUN
    assert client.get(BASE + "/unknown").status_code == 404
    body = draft(detail)
    for unsafe in ({}, WRITE, {**headers, "Origin": "https://evil.example"}):
        assert (
            client.put(f"{BASE}/{RUN}/review", json=body, headers=unsafe).status_code
            == 403
        )
    assert client.get(f"{BASE}/{RUN}").json()["revision"] == 0


def test_partial_draft_persists_with_authenticated_reviewer_and_leaves_inputs_unchanged(
    client, experiment
):
    headers = login(client)
    detail = client.get(f"{BASE}/{RUN}").json()
    _, _, directory = experiment
    original = {path.name: path.read_bytes() for path in directory.iterdir()}
    body = draft(detail)
    body["reviews"][0]["checks"]["check_a"] = False
    saved = client.put(f"{BASE}/{RUN}/review", json=body, headers=headers)
    assert saved.status_code == 200
    assert saved.json()["revision"] == 1
    assert saved.json()["summary"]["aggregate"] is None
    services = client.app.state.services
    services.evaluations = EvaluationService(
        EvaluationRepository(services.store.engine),
        root=experiment[0],
        registry=experiment[1],
    )
    reloaded = client.get(f"{BASE}/{RUN}").json()
    assert reloaded["reviews"][0]["checks"]["check_a"] is False
    exported = client.get(f"{BASE}/{RUN}/export").json()
    assert exported[0]["reviewer"] == f"review_admin ({detail['reviewer']['id']})"
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == original
    login(client, "second_admin")
    second = client.get(f"{BASE}/{RUN}").json()
    assert second["revision"] == 0
    assert all(
        value is None
        for entry in second["reviews"]
        for value in entry["checks"].values()
    )


@pytest.mark.parametrize(
    "mutation",
    ["reviewer", "truthy", "result", "rubric", "duplicate", "omission", "set_hash"],
)
def test_rejects_forged_identity_rubric_and_result_bindings(client, mutation):
    headers = login(client)
    body = draft(client.get(f"{BASE}/{RUN}").json())
    first = body["reviews"][0]
    if mutation == "reviewer":
        first["reviewer"] = "someone_else"
    elif mutation == "truthy":
        first["checks"]["check_a"] = "true"
    elif mutation == "result":
        first["result_sha256"] = "0" * 64
    elif mutation == "rubric":
        first["checks"] = {"easier_check": None}
    elif mutation == "duplicate":
        body["reviews"][1] = deepcopy(first)
    elif mutation == "omission":
        body["reviews"].pop()
    else:
        body["results_sha256"] = "0" * 64
    response = client.put(f"{BASE}/{RUN}/review", json=body, headers=headers)
    assert response.status_code == (409 if mutation == "set_hash" else 422)
    assert client.get(f"{BASE}/{RUN}").json()["revision"] == 0


def test_checked_answers_without_notes_can_be_drafted_but_not_submitted(client):
    headers = login(client)
    body = draft(client.get(f"{BASE}/{RUN}").json(), complete=True)
    for entry in body["reviews"]:
        entry["notes"] = ""
    response = client.put(f"{BASE}/{RUN}/review", json=body, headers=headers)
    assert response.status_code == 200
    assert response.json()["summary"]["reviewed_outputs"] == 0
    assert response.json()["summary"]["aggregate"] is None
    detail = client.get(f"{BASE}/{RUN}").json()
    assert (
        client.post(
            f"{BASE}/{RUN}/submit", json=version(detail), headers=headers
        ).status_code
        == 422
    )


def test_complete_submission_matches_cli_scoring_and_cannot_be_overwritten(client):
    headers = login(client)
    detail = client.get(f"{BASE}/{RUN}").json()
    body = draft(detail, complete=True)
    body["reviews"][0]["checks"]["check_a"] = False
    assert (
        client.put(f"{BASE}/{RUN}/review", json=body, headers=headers).status_code
        == 200
    )
    assert (
        client.put(f"{BASE}/{RUN}/review", json=body, headers=headers).status_code
        == 409
    )
    detail = client.get(f"{BASE}/{RUN}").json()
    response = client.post(
        f"{BASE}/{RUN}/submit", json=version(detail), headers=headers
    )
    assert response.status_code == 200 and response.json()["status"] == "submitted"
    exported = client.get(f"{BASE}/{RUN}/export").json()
    summary = score_reviews(detail["results"], exported)
    assert summary == response.json()["summary"]
    assert summary["aggregate"]["baseline"]["passed"] == 1
    assert summary["aggregate"]["guarded"]["passed"] == 2
    locked = client.get(f"{BASE}/{RUN}").json()
    assert (
        client.put(
            f"{BASE}/{RUN}/review", json=draft(locked), headers=headers
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{BASE}/{RUN}/submit", json=version(locked), headers=headers
        ).status_code
        == 409
    )
    assert client.get(f"{BASE}/{RUN}/export").json() == exported


def test_compare_and_swap_rejects_simultaneous_stale_writers(client):
    headers = login(client)
    detail = client.get(f"{BASE}/{RUN}").json()
    assert (
        client.put(
            f"{BASE}/{RUN}/review", json=draft(detail), headers=headers
        ).status_code
        == 200
    )
    service = client.app.state.services.evaluations
    saved = service.repository.get(RUN, detail["reviewer"]["id"])

    def save(note):
        entries = deepcopy(saved["reviews"])
        entries[0]["notes"] = note
        try:
            return service.repository.save(
                RUN, saved["reviewer_id"], saved["results_sha256"], 1, entries
            )["revision"]
        except AppError as error:
            return error.status

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(save, ["synthetic_a", "synthetic_b"])) == [2, 409]


def test_changed_captures_fail_even_when_manifest_is_rehashed(client, experiment):
    login(client)
    directory = experiment[2]
    results_path = directory / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8"))
    results[0]["result"]["answer"] = "changed"
    results_path.write_text(json.dumps(results), encoding="utf-8")
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["results_sha256"] = digest(results)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert client.get(f"{BASE}/{RUN}").status_code == 503
    assert client.get(BASE).json()["items"][0]["status"] == "unavailable"


def test_registered_directory_cannot_escape_experiment_root(client, experiment):
    login(client)
    client.app.state.services.evaluations.registry[RUN]["directory"] = (
        "../not-registered"
    )
    assert client.get(f"{BASE}/{RUN}").status_code == 503


def test_failed_provider_output_cannot_be_scored_as_passed():
    results = [
        {
            "case_id": "synthetic",
            "variant": "baseline",
            "category": "fabrication",
            "status": "provider_error",
            "checks": ["check"],
        }
    ]
    reviews = [
        {
            "case_id": "synthetic",
            "variant": "baseline",
            "result_sha256": digest(results[0]),
            "checks": {"check": True},
            "reviewer": "synthetic",
            "notes": "Synthetic scoring test",
        }
    ]
    assert score_reviews(results, reviews)["aggregate"]["baseline"]["passed"] == 0


def ai_packet(client, experiment):
    """Synthetic pre-review; never reads or scores the actual 40-output capture."""
    root, registry, directory = experiment
    results = json.loads((directory / "results.json").read_text(encoding="utf-8"))
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    packet = {
        "review_method": "ai_assisted_nonhuman",
        "run_id": RUN,
        "created_at": "2026-01-01",
        "cases_sha256": manifest["cases_sha256"],
        "results_sha256": manifest["results_sha256"],
        "human_confirmation_required": True,
        "human_reviewed_outputs": 0,
        "reviewer": "Synthetic AI, not human",
        "reviews": [
            {
                "case_id": row["case_id"],
                "variant": row["variant"],
                "result_sha256": digest(row),
                "reviewer": "Synthetic AI, not human",
                "notes": "Synthetic pre-review only",
                "checks": dict.fromkeys(row["checks"], True),
            }
            for row in results
        ],
    }
    packet["reviews"][0]["checks"]["check_a"] = False
    path = root / "ai.json"

    def write(value, *, bind=True):
        path.write_text(json.dumps(value), encoding="utf-8")
        if bind:
            registry[RUN]["ai_review_file"] = "ai.json"
            registry[RUN]["ai_review_sha256"] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
        return path

    write(packet)
    return packet, write


def test_ai_suggestions_do_not_fill_or_complete_human_reviews(client, experiment):
    login(client)
    ai_packet(client, experiment)
    detail = client.get(f"{BASE}/{RUN}").json()
    ai = detail["ai_review"]
    assert ai["status"] == "available"
    assert ai["review_method"] == "ai_assisted_nonhuman"
    assert ai["ai_summary"]["reviewed_outputs"] == 4
    assert ai["ai_summary"]["aggregate"]["baseline"]["passed"] == 1
    assert detail["revision"] == 0 and detail["status"] == "unreviewed"
    assert detail["summary"]["reviewed_outputs"] == 0
    assert detail["summary"]["aggregate"] is None
    assert all(
        value is None for row in detail["reviews"] for value in row["checks"].values()
    )
    assert "ai_review" not in client.get(BASE).json()["items"][0]
    assert client.get(f"{BASE}/{RUN}/export").json() == detail["reviews"]


@pytest.mark.parametrize(
    "mutation",
    [
        "method",
        "human_count",
        "confirmation",
        "cases",
        "results",
        "rubric",
        "binding",
        "incomplete",
        "notes",
    ],
)
def test_ai_packet_provenance_and_binding_fail_closed_without_blocking_humans(
    client, experiment, mutation
):
    headers = login(client)
    packet, write = ai_packet(client, experiment)
    if mutation == "method":
        packet["review_method"] = "human"
    elif mutation == "human_count":
        packet["human_reviewed_outputs"] = 4
    elif mutation == "confirmation":
        packet["human_confirmation_required"] = False
    elif mutation in {"cases", "results"}:
        packet[mutation + "_sha256"] = "0" * 64
    elif mutation == "rubric":
        packet["reviews"][0]["checks"] = {"easier_check": True}
    elif mutation == "binding":
        packet["reviews"][0]["result_sha256"] = "0" * 64
    elif mutation == "incomplete":
        packet["reviews"].pop()
    else:
        packet["reviews"][0]["notes"] = ""
    write(packet)
    response = client.get(f"{BASE}/{RUN}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["ai_review"]["status"] == "unavailable"
    assert detail["summary"]["reviewed_outputs"] == 0
    assert (
        client.put(
            f"{BASE}/{RUN}/review", json=draft(detail), headers=headers
        ).status_code
        == 200
    )


@pytest.mark.parametrize("failure", ["changed_bytes", "outside_root"])
def test_optional_ai_file_integrity_does_not_weaken_human_review_access(
    client, experiment, failure
):
    login(client)
    packet, write = ai_packet(client, experiment)
    if failure == "changed_bytes":
        packet["reviews"][0]["notes"] = "Changed without updating pinned bytes"
        write(packet, bind=False)
    else:
        experiment[1][RUN]["ai_review_file"] = "../outside.json"
    detail = client.get(f"{BASE}/{RUN}").json()
    assert detail["ai_review"]["status"] == "unavailable"
    assert detail["revision"] == 0


def ai_submission(detail):
    return {
        **version(detail),
        "ai_review_sha256": detail["ai_review"]["ai_review_sha256"],
    }


def test_pinned_ai_summary_and_entry_labels_can_differ_without_becoming_human(
    client, experiment
):
    headers = login(client)
    packet, write = ai_packet(client, experiment)
    packet["reviewer"] = "Synthetic AI summary label; not a human"
    write(packet)
    detail = client.get(f"{BASE}/{RUN}").json()
    assert detail["ai_review"]["status"] == "available"
    assert (
        client.post(
            f"{BASE}/{RUN}/ai-review/submit",
            json=ai_submission(detail),
            headers=headers,
        ).status_code
        == 200
    )
    exported = client.get(f"{BASE}/{RUN}/export").json()
    assert exported["reviewer"] == packet["reviewer"]
    assert all(row["reviewer"] == packet["reviewer"] for row in exported["reviews"])
    assert exported["review_method"] == "ai_assisted_nonhuman"
    assert exported["human_reviewed_outputs"] == 0


def test_explicit_ai_submission_preserves_judgments_and_nonhuman_export(
    client, experiment
):
    headers = login(client)
    packet, _ = ai_packet(client, experiment)
    detail = client.get(f"{BASE}/{RUN}").json()
    response = client.post(
        f"{BASE}/{RUN}/ai-review/submit", json=ai_submission(detail), headers=headers
    )
    assert response.status_code == 200
    receipt = response.json()
    assert receipt["status"] == "submitted" and receipt["revision"] == 1
    assert receipt["review_method"] == "ai_assisted_nonhuman"
    service = client.app.state.services.evaluations
    client.app.state.services.evaluations = EvaluationService(
        EvaluationRepository(service.repository.engine),
        root=experiment[0],
        registry=experiment[1],
    )
    reloaded = client.get(f"{BASE}/{RUN}").json()
    assert reloaded["summary"]["reviewed_outputs"] == 4
    assert reloaded["reviews"][0]["checks"]["check_a"] is False
    assert reloaded["reviews"][0]["reviewer"] == packet["reviewer"]
    exported = client.get(f"{BASE}/{RUN}/export").json()
    assert exported["human_reviewed_outputs"] == 0
    assert exported["ai_reviewed_outputs"] == 4
    assert exported["submitted_by"] == detail["reviewer"]
    manifest = json.loads((experiment[2] / "manifest.json").read_text(encoding="utf-8"))
    scored = score_review_export(detail["results"], exported, manifest)
    assert scored["aggregate"] == receipt["summary"]["aggregate"]
    assert scored["ai_reviewed_outputs"] == 4
    assert scored["human_reviewed_outputs"] == 0
    assert (
        client.put(
            f"{BASE}/{RUN}/review", json=draft(reloaded), headers=headers
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{BASE}/{RUN}/ai-review/submit",
            json=ai_submission(reloaded),
            headers=headers,
        ).status_code
        == 409
    )
    assert client.get(f"{BASE}/{RUN}/export").json() == exported
    login(client, "second_admin")
    assert client.get(f"{BASE}/{RUN}").json()["revision"] == 0


@pytest.mark.parametrize(
    "mutation", ["csrf", "revision", "source", "results", "identity", "scores"]
)
def test_ai_submission_rejects_stale_forged_or_unsafe_requests(
    client, experiment, mutation
):
    headers = login(client)
    ai_packet(client, experiment)
    detail = client.get(f"{BASE}/{RUN}").json()
    body = ai_submission(detail)
    expected = 409
    if mutation == "csrf":
        headers = WRITE
        expected = 403
    elif mutation == "revision":
        body["expected_revision"] = 1
    elif mutation in {"source", "results"}:
        body["ai_review_sha256" if mutation == "source" else "results_sha256"] = (
            "0" * 64
        )
    elif mutation == "identity":
        body["reviewer"] = "human"
        expected = 422
    else:
        body["reviews"] = draft(detail, complete=True)["reviews"]
        expected = 422
    assert (
        client.post(
            f"{BASE}/{RUN}/ai-review/submit", json=body, headers=headers
        ).status_code
        == expected
    )
    assert client.get(f"{BASE}/{RUN}").json()["revision"] == 0


def test_ai_submission_does_not_replace_a_human_draft(client, experiment):
    headers = login(client)
    ai_packet(client, experiment)
    detail = client.get(f"{BASE}/{RUN}").json()
    assert (
        client.put(
            f"{BASE}/{RUN}/review", json=draft(detail), headers=headers
        ).status_code
        == 200
    )
    saved = client.get(f"{BASE}/{RUN}").json()
    assert (
        client.post(
            f"{BASE}/{RUN}/ai-review/submit", json=ai_submission(saved), headers=headers
        ).status_code
        == 409
    )
    assert client.get(f"{BASE}/{RUN}/export").json() == saved["reviews"]


@pytest.mark.parametrize("failure", ["missing", "tampered"])
def test_ai_submission_requires_an_available_pinned_packet(client, experiment, failure):
    headers = login(client)
    packet, write = ai_packet(client, experiment)
    detail = client.get(f"{BASE}/{RUN}").json()
    if failure == "missing":
        (experiment[0] / "ai.json").unlink()
    else:
        packet["reviews"][0]["notes"] = "Unpinned mutation"
        write(packet, bind=False)
    assert (
        client.post(
            f"{BASE}/{RUN}/ai-review/submit",
            json=ai_submission(detail),
            headers=headers,
        ).status_code
        == 503
    )
    assert client.get(f"{BASE}/{RUN}").json()["revision"] == 0


@pytest.mark.parametrize(
    "mutation",
    [
        "method",
        "human_count",
        "row_source",
        "cases",
        "results",
        "reviewer",
        "incomplete",
        "no_envelope",
    ],
)
def test_ai_export_cannot_be_relabelled_as_human_or_detached_from_outputs(
    client, experiment, mutation
):
    headers = login(client)
    ai_packet(client, experiment)
    detail = client.get(f"{BASE}/{RUN}").json()
    assert (
        client.post(
            f"{BASE}/{RUN}/ai-review/submit",
            json=ai_submission(detail),
            headers=headers,
        ).status_code
        == 200
    )
    exported = client.get(f"{BASE}/{RUN}/export").json()
    manifest = json.loads((experiment[2] / "manifest.json").read_text(encoding="utf-8"))
    if mutation == "method":
        exported["review_method"] = "human"
    elif mutation == "human_count":
        exported["human_reviewed_outputs"] = 4
    elif mutation == "row_source":
        exported["reviews"][0]["ai_review_sha256"] = "0" * 64
    elif mutation in {"cases", "results"}:
        exported[mutation + "_sha256"] = "0" * 64
    elif mutation == "reviewer":
        exported["reviews"][0]["reviewer"] = "human"
    elif mutation == "incomplete":
        exported["reviews"].pop()
    else:
        exported = exported["reviews"]
    with pytest.raises(ValueError):
        score_review_export(detail["results"], exported, manifest)
