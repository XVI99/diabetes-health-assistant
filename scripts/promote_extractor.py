# 第8阶段实现；对应讲解见 doc/08 阶段教程。
import argparse
import json
from pathlib import Path

from training.contracts import digest_bytes
from training.evaluation import promotion_checks

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--served-model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    review = json.loads(args.review.read_text(encoding="utf-8"))
    checks = promotion_checks(report, review)
    if not all(checks.values()):
        raise SystemExit("Release rejected: " + ", ".join(key for key, passed in checks.items() if not passed))
    if args.output.exists():
        raise ValueError("release output must be new")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {
                "purpose": "extract",
                "approved": True,
                "served_model": args.served_model,
                "report": str(args.report.resolve()),
                "report_sha256": digest_bytes(args.report.read_bytes()),
                "review": review,
                "checks": checks,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("Local release manifest written. Configure only the extraction route after deployment checks.")
