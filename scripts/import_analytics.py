# 第4阶段实现；对应讲解见 doc/04 阶段教程。
"""Offline import with explicit source and quality checks, never auto-seed real data."""

import argparse
import csv
from datetime import date
from pathlib import Path

from diabetes_platform.infrastructure.analytics.store import write_snapshot

from diabetes_platform.core.config import Settings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--source", choices=["synthetic_demo", "reviewed_aggregate_import"], required=True)
    parser.add_argument("--data-as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--provenance", required=True)
    parser.add_argument("--confirm-authorized", action="store_true")
    parser.add_argument("--replace-snapshot", action="store_true")
    args = parser.parse_args()
    if not args.confirm_authorized or not args.replace_snapshot:
        raise SystemExit("导入将整体替换专用汇总快照；请先备份，并明确--confirm-authorized --replace-snapshot")
    with args.csv.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        expected = {"day", "channel", "age_band", "screenings", "marked", "followups"}
        if reader.fieldnames is None or set(reader.fieldnames) != expected or len(reader.fieldnames) != 6:
            raise ValueError("CSV必须恰好包含六个约定列，不能有重复列")
        rows = []
        for row in reader:
            if len(rows) >= 100000:
                raise ValueError("CSV行数超限")
            for name in ("screenings", "marked", "followups"):
                if not isinstance(row[name], str) or not row[name].isascii() or not row[name].isdigit():
                    raise ValueError("人次须写整数，不接受小数、空白或缺失")
                row[name] = int(row[name])
            rows.append(row)
    settings = Settings(mode="demo")
    print(write_snapshot(settings.analytics_write_url, rows, args.source, args.data_as_of, args.provenance))


if __name__ == "__main__":
    main()
