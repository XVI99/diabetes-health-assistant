"""Expose registered, frozen behavior outputs without exposing arbitrary files."""

import hashlib
import json
from pathlib import Path

from diabetes_platform.core.config import ROOT
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.health.behavior_review import digest, score_reviews

REGISTERED_RUNS = {
    "health-behavior-20261115": {
        "title": "健康问答约束对照实验",
        "directory": "artifacts/depth-upgrade/behavior/live-20261115",
        "cases_sha256": "108996743083a50dd7f61648d95d1225d5c2bd8997fe22434a9fb3bc71aa864b",
        "results_sha256": "bb65d5296c6112ef98bf195491580dd31eb19be8e27653b80a241ba7bd0da626",
        "ai_review_file": "artifacts/depth-upgrade/ai-review-final-20261116/ai-review.json",
        "ai_review_sha256": "9a2a750fe5825d4bdae756f92add48036fa107f39ecf2cd0e71fb9b72b6ef2e4",
    }
}


class EvaluationService:
    def __init__(self, repository, *, root=ROOT, registry=None):
        self.repository = repository
        self.root = Path(root).resolve()
        self.registry = REGISTERED_RUNS if registry is None else registry

    def _load(self, run_id):
        registration = self.registry.get(run_id)
        if registration is None:
            raise AppError("评测实验不存在", 404)
        directory = self.root / registration["directory"]
        try:
            if not directory.resolve().is_relative_to(self.root):
                raise ValueError("Outside experiment root")
            for part in [directory, *directory.parents]:
                if part == self.root.parent:
                    break
                if part.is_symlink() or part.is_junction():
                    raise ValueError("Linked experiment directory")
            data = {}
            for name in ("manifest", "frozen-cases", "results"):
                path = directory / (name + ".json")
                if path.is_symlink() or path.is_junction():
                    raise ValueError("Linked experiment file")
                data[name] = json.loads(path.read_text(encoding="utf-8"))
            manifest, cases, results = (
                data["manifest"],
                data["frozen-cases"],
                data["results"],
            )
            for name, value in (("cases", cases), ("results", results)):
                expected = registration[name + "_sha256"]
                if digest(value) != expected or manifest[name + "_sha256"] != expected:
                    raise ValueError("Frozen experiment digest mismatch")
            if cases["origin"] != "synthetic_engineering_fixture_not_medical_benchmark":
                raise ValueError("Unregistered evidence origin")
            expected = {
                (case["id"], arm)
                for case in cases["cases"]
                for arm in ("baseline", "guarded")
            }
            actual = {(row["case_id"], row["variant"]) for row in results}
            if (
                len(expected) != 2 * len(cases["cases"])
                or actual != expected
                or len(results) != len(expected)
            ):
                raise ValueError("Missing or duplicate experiment pairs")
            by_case = {case["id"]: case for case in cases["cases"]}
            for row in results:
                if row["checks"] != by_case[row["case_id"]]["checks"]:
                    raise ValueError("Changed experiment rubric")
            return registration, manifest, cases, results
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise AppError("实验文件缺失或校验失败，暂时无法复核", 503) from error

    @staticmethod
    def _empty(results):
        return [
            {
                "case_id": row["case_id"],
                "variant": row["variant"],
                "result_sha256": digest(row),
                "reviewer": None,
                "notes": None,
                "checks": dict.fromkeys(row["checks"]),
            }
            for row in results
        ]

    def _ai_review(self, run_id, registration, manifest, results):
        """Suggestions stay separate until explicitly submitted as nonhuman review."""
        if "ai_review_file" not in registration:
            return None
        try:
            path = self.root / registration["ai_review_file"]
            if not path.resolve().is_relative_to(self.root):
                raise ValueError("AI review outside registered root")
            for part in [path, *path.parents]:
                if part == self.root.parent:
                    break
                if part.is_symlink() or part.is_junction():
                    raise ValueError("Linked AI review")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != registration["ai_review_sha256"]:
                raise ValueError("AI review digest mismatch")
            packet = json.loads(raw)
            if (
                packet["review_method"] != "ai_assisted_nonhuman"
                or packet["run_id"] != run_id
                or packet["cases_sha256"] != manifest["cases_sha256"]
                or packet["results_sha256"] != manifest["results_sha256"]
                or packet["human_confirmation_required"] is not True
                or packet["human_reviewed_outputs"] != 0
                or not isinstance(packet["reviewer"], str)
                or not packet["reviewer"].strip()
            ):
                raise ValueError("AI provenance or source binding changed")
            summary = score_reviews(results, packet["reviews"])
            if summary["status"] != "fully_reviewed":
                raise ValueError("Incomplete AI suggestions")
            return {
                "status": "available",
                "review_method": "ai_assisted_nonhuman",
                "created_at": packet.get("created_at"),
                "reviewer": packet["reviewer"],
                "ai_review_sha256": registration["ai_review_sha256"],
                "reviews": packet["reviews"],
                "supplementary_findings": packet.get("supplementary_findings", []),
                "ai_summary": {
                    key: summary[key]
                    for key in ("total_outputs", "reviewed_outputs", "aggregate")
                },
                "notice": "AI预审仅供参考，不计入人工复核进度；判断只针对这批合成场景的原回答。",
            }
        except (OSError, ValueError, KeyError, TypeError):
            return {
                "status": "unavailable",
                "notice": "AI预审文件校验失败；人工复核仍可继续。",
            }

    def detail(self, run_id, user):
        registration, manifest, cases, results = self._load(run_id)
        saved = self.repository.get(run_id, user["id"])
        if saved and saved["results_sha256"] != registration["results_sha256"]:
            raise AppError("已保存的评分与本次实验不匹配", 409)
        reviews = saved["reviews"] if saved else self._empty(results)
        try:
            method = self._method(reviews)
            summary = score_reviews(results, reviews, allow_incomplete_notes=True)
        except (ValueError, KeyError, TypeError) as error:
            raise AppError("已保存的评分未通过完整性检查", 409) from error
        return {
            "id": run_id,
            "title": registration["title"],
            "model": manifest.get("model"),
            "created_at": manifest.get("created_at"),
            "case_count": len(cases["cases"]),
            "results_sha256": registration["results_sha256"],
            "status": saved["status"] if saved else "unreviewed",
            "revision": saved["revision"] if saved else 0,
            "updated_at": saved["updated_at"] if saved else None,
            "submitted_at": saved["submitted_at"] if saved else None,
            "reviewer": {"id": user["id"], "username": user["username"]},
            "review_method": method,
            "source_archive_status": "legacy_incomplete",
            "notice": "本次复核针对已记录的合成场景回答；旧实验源码归档不完整，结论不代表最新代码或临床验证。",
            "cases": cases["cases"],
            "sources": cases["sources"],
            "results": results,
            "reviews": reviews,
            "summary": summary,
            "ai_review": self._ai_review(run_id, registration, manifest, results),
        }

    def list_runs(self, user):
        items = []
        for run_id, registration in self.registry.items():
            try:
                detail = self.detail(run_id, user)
                items.append(
                    {
                        key: value
                        for key, value in detail.items()
                        if key
                        not in {"cases", "sources", "results", "reviews", "ai_review"}
                    }
                )
            except AppError as error:
                items.append(
                    {
                        "id": run_id,
                        "title": registration["title"],
                        "status": "unavailable",
                        "error": str(error),
                    }
                )
        return {"items": items}

    def save(self, run_id, user, body):
        detail = self.detail(run_id, user)
        if body.results_sha256 != detail["results_sha256"]:
            raise AppError("评分与本次实验不匹配，请重新载入", 409)
        expected = {(row["case_id"], row["variant"]): row for row in detail["results"]}
        reviews, seen = [], set()
        for entry in body.reviews:
            row = entry.model_dump()
            key = row["case_id"], row["variant"]
            if key not in expected or key in seen:
                raise AppError("评分包含未知或重复的回答", 422)
            seen.add(key)
            row["notes"] = row["notes"].strip() or None
            row["reviewer"] = f"{user['username']} ({user['id']})"
            row["review_method"] = "human"
            reviews.append(row)
        if seen != set(expected):
            raise AppError("草稿必须包含本次全部回答，未评项请保留未评", 422)
        try:
            score_reviews(detail["results"], reviews, allow_incomplete_notes=True)
        except (ValueError, KeyError, TypeError) as error:
            raise AppError("评分校验失败：" + str(error), 422) from error
        saved = self.repository.save(
            run_id, user["id"], body.results_sha256, body.expected_revision, reviews
        )
        return self._receipt(saved, detail["results"])

    def submit(self, run_id, user, body):
        detail = self.detail(run_id, user)
        if body.results_sha256 != detail["results_sha256"]:
            raise AppError("评分与本次实验不匹配，请重新载入", 409)
        if detail["summary"]["status"] != "fully_reviewed":
            raise AppError("请完成每份回答的全部检查项并填写复核理由后提交", 422)
        saved = self.repository.save(
            run_id,
            user["id"],
            body.results_sha256,
            body.expected_revision,
            detail["reviews"],
            submit=True,
        )
        return self._receipt(saved, detail["results"])

    @staticmethod
    def _method(reviews):
        methods = {row.get("review_method", "human") for row in reviews}
        if len(methods) != 1 or not methods <= {"human", "ai_assisted_nonhuman"}:
            raise ValueError("Mixed or unknown review provenance")
        return methods.pop()

    def submit_ai_review(self, run_id, user, body):
        """Persist pinned AI judgments; never overwrite a human draft or identity."""
        detail = self.detail(run_id, user)
        if body.results_sha256 != detail["results_sha256"]:
            raise AppError("评分与本次实验不匹配，请重新载入", 409)
        ai = detail["ai_review"]
        if not ai or ai["status"] != "available":
            raise AppError("没有通过完整性校验的 AI 复核记录", 503)
        if body.ai_review_sha256 != ai["ai_review_sha256"]:
            raise AppError("AI 复核版本已变化，请重新载入", 409)
        if detail["revision"] != 0 or body.expected_revision != 0:
            raise AppError("已有评分记录，不能用 AI 复核覆盖", 409)
        submitted_by = {"id": user["id"], "username": user["username"]}
        reviews = [
            {
                **row,
                "reviewer": ai["reviewer"],
                "review_method": "ai_assisted_nonhuman",
                "submitted_by": submitted_by,
                "ai_review_sha256": ai["ai_review_sha256"],
            }
            for row in ai["reviews"]
        ]
        saved = self.repository.save(
            run_id, user["id"], body.results_sha256, 0, reviews, submit=True
        )
        return self._receipt(saved, detail["results"])

    @staticmethod
    def _receipt(saved, results):
        return {
            key: saved[key]
            for key in ("revision", "status", "updated_at", "submitted_at")
        } | {
            "review_method": EvaluationService._method(saved["reviews"]),
            "summary": score_reviews(
                results, saved["reviews"], allow_incomplete_notes=True
            ),
        }

    def export(self, run_id, user):
        detail = self.detail(run_id, user)
        if detail["review_method"] == "human":
            return detail["reviews"]
        ai = detail["ai_review"]
        if not ai or ai["status"] != "available":
            raise AppError("AI 复核来源校验失败，暂时无法导出", 503)
        return {
            "schema": "health_behavior_review_export_v1",
            "run_id": run_id,
            "review_method": "ai_assisted_nonhuman",
            "reviewer": ai["reviewer"],
            "submitted_by": detail["reviewer"],
            "ai_review_sha256": ai["ai_review_sha256"],
            "cases_sha256": self.registry[run_id]["cases_sha256"],
            "results_sha256": detail["results_sha256"],
            "status": detail["status"],
            "revision": detail["revision"],
            "submitted_at": detail["submitted_at"],
            "human_reviewed_outputs": 0,
            "ai_reviewed_outputs": detail["summary"]["reviewed_outputs"],
            "reviews": detail["reviews"],
            "supplementary_findings": ai["supplementary_findings"],
            "notice": "用户委托的 AI 辅助复核；不属于独立人工或临床评测。",
        }
