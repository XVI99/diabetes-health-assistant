"""Deterministic owner-scoped statistics; no personal data or question leaves the host."""

import math
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from diabetes_platform.domain.health.features import (
    CHOICES,
    SCHEMA_VERSION,
    describe_features,
    validate_features,
)
from diabetes_platform.domain.personal.analysis_planning import METRIC_LABELS, NUMERIC


def value_label(metric, value):
    if metric in CHOICES:
        return CHOICES[metric][int(value) - 1]
    return "是" if value == 1 else "否"


def prepare_records(rows):
    valid, rejected = [], []
    for row in rows:
        prediction = row.get("prediction") or {}
        try:
            if not isinstance(prediction, dict):
                raise TypeError("invalid prediction object")
            if prediction.get("schema_version") != SCHEMA_VERSION:
                raise ValueError("unsupported questionnaire")
            features = validate_features(prediction["features"])
            score = prediction["score"]
            if (
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not math.isfinite(score)
                or not 0 <= score <= 1
            ):
                raise ValueError("invalid score")
            if (
                not isinstance(prediction["model_version"], str)
                or not prediction["model_version"]
            ):
                raise ValueError("missing model version")
            stamp = datetime.fromisoformat(row["created_at"])
            if stamp.tzinfo is None:
                raise ValueError("missing timezone")
            valid.append(
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "day": stamp.astimezone(ZoneInfo("Asia/Shanghai"))
                    .date()
                    .isoformat(),
                    "score": float(score),
                    "features": features,
                    "model_version": prediction["model_version"],
                    "schema_version": prediction["schema_version"],
                }
            )
        except (KeyError, TypeError, ValueError):
            rejected.append(row["id"])
    return valid, rejected


def version_key(row, metric):
    return (
        f"{row['schema_version']} / {row['model_version']}"
        if metric == "score"
        else row["schema_version"]
    )


def bucket(day, group):
    stamp = datetime.fromisoformat(day).date()
    if group == "week":
        return (stamp - timedelta(days=stamp.weekday())).isoformat()
    return stamp.replace(day=1).isoformat() if group == "month" else day


def describe_group(rows, metric):
    if metric == "count":
        return {"count": len(rows), "value": len(rows)}
    values = [
        row["score"] if metric == "score" else row["features"][metric] for row in rows
    ]
    if metric in NUMERIC:
        series = pd.Series(values, dtype="float64")
        return {
            "count": len(values),
            "mean": float(series.mean()),
            "min": float(series.min()),
            "max": float(series.max()),
            "first": values[0],
            "last": values[-1],
            "change": values[-1] - values[0],
        }
    series = pd.Series(values, dtype="int64")
    return {
        "count": len(values),
        "distribution": [
            {
                "value": int(value),
                "label": value_label(metric, value),
                "count": int(count),
                "ratio": float(count / len(values)),
            }
            for value, count in sorted(series.value_counts().items())
        ],
    }


def aggregate(rows, plan):
    summaries, trends = defaultdict(list), defaultdict(list)
    for row in rows:
        version = version_key(row, plan.metric) if plan.metric != "count" else "all"
        summaries[version].append(row)
        trends[(bucket(row["day"], plan.group_by), version)].append(row)
    return {
        "groups": [
            {"version": version, **describe_group(items, plan.metric)}
            for version, items in sorted(summaries.items())
        ],
        "trend": [
            {"period": period, "version": version, **describe_group(items, plan.metric)}
            for (period, version), items in sorted(trends.items())
        ],
    }


def compare_records(rows, metric):
    if len(rows) < 2:
        return {
            "status": "insufficient_records",
            "message": "所选范围至少需要两条有效测评记录。",
        }
    before, after = rows[-2:]
    schema_ok = before["schema_version"] == after["schema_version"]
    score_ok = schema_ok and before["model_version"] == after["model_version"]
    meanings = [
        {item["name"]: item["meaning"] for item in describe_features(row["features"])}
        for row in [before, after]
    ]
    changes = [
        {
            "field": key,
            "label": METRIC_LABELS[key],
            "before": before["features"][key],
            "after": after["features"][key],
            "before_label": meanings[0][key],
            "after_label": meanings[1][key],
        }
        for key in before["features"]
        if before["features"][key] != after["features"][key]
    ]
    return {
        "status": "compared",
        "kind": "records",
        "before": before,
        "after": after,
        "comparable": score_ok,
        "score_delta": after["score"] - before["score"] if score_ok else None,
        "metric_delta": (
            (after["score"] - before["score"])
            if metric == "score" and score_ok
            else after["features"][metric] - before["features"][metric]
            if metric in NUMERIC - {"score"} and schema_ok
            else None
        ),
        "changes": changes,
        "notice": "仅比较记录和模型输出，不是疾病变化的因果解释；不同模型版本不直接计算分数差。",
    }


def compare_periods(report, baseline, metric):
    left = {group["version"]: group for group in baseline["groups"]}
    right = {group["version"]: group for group in report["groups"]}
    comparisons = []
    for version in sorted(left.keys() & right.keys()):
        a, b = left[version], right[version]
        if metric in NUMERIC:
            value = {
                "baseline": a["mean"],
                "report": b["mean"],
                "delta": b["mean"] - a["mean"],
            }
        elif metric == "count":
            value = {
                "baseline": a["count"],
                "report": b["count"],
                "delta": b["count"] - a["count"],
            }
        else:
            ac = {item["value"]: item for item in a["distribution"]}
            bc = {item["value"]: item for item in b["distribution"]}
            value = {
                "distribution": [
                    {
                        "label": value_label(metric, code),
                        "baseline_ratio": ac.get(code, {}).get("ratio", 0),
                        "report_ratio": bc.get(code, {}).get("ratio", 0),
                        "delta": bc.get(code, {}).get("ratio", 0)
                        - ac.get(code, {}).get("ratio", 0),
                    }
                    for code in sorted(ac.keys() | bc.keys())
                ]
            }
        comparisons.append({"version": version, **value})
    return {
        "kind": "periods",
        "status": "compared" if comparisons else "incomparable",
        "items": comparisons,
        "unmatched_versions": sorted(left.keys() ^ right.keys()),
        "notice": "按同版本分别比较；本期和上期可能天数不同，记录数不是日均；分类字段比较选项比例，不平均编码。",
    }


def build_analysis(snapshot, plan):
    report, rejected = prepare_records(snapshot["periods"]["report"])
    baseline, baseline_rejected = prepare_records(
        snapshot["periods"].get("baseline", [])
    )
    aggregation = aggregate(report, plan)
    result = {
        "status": "completed" if report else "empty",
        "metric": plan.metric,
        "label": METRIC_LABELS[plan.metric],
        "record_count": len(report),
        "scanned_count": len(snapshot["periods"]["report"]),
        "excluded_count": len(rejected),
        "baseline_excluded_count": len(baseline_rejected),
        **aggregation,
        "records": report[::-1][plan.offset : plan.offset + plan.limit]
        if plan.action == "records"
        else [],
        "pagination": {
            "limit": plan.limit,
            "offset": plan.offset,
            "total": len(report),
        },
        "warnings": [],
        "comparison": None,
        "explanation": None,
    }
    if rejected or baseline_rejected:
        result["warnings"].append(
            "部分记录字段版本不受支持或数据校验失败，已从统计中排除；排除数量单独显示，未按当前问卷解释旧数据。"
        )
    if plan.action == "compare":
        if plan.baseline_start is not None:
            baseline_aggregation = aggregate(baseline, plan)
            result["baseline"] = {"record_count": len(baseline), **baseline_aggregation}
            result["comparison"] = compare_periods(
                aggregation, baseline_aggregation, plan.metric
            )
        else:
            result["comparison"] = compare_records(report, plan.metric)
    label = result["label"]
    lines = [
        f"上海时区{plan.start}至{plan.end}，共有{len(report)}条有效测评记录，排除{len(rejected)}条。"
    ]
    for group in result["groups"]:
        if plan.metric in NUMERIC:
            lines.append(
                f"{label}（{group['version']}）：{group['count']}条记录，均值{group['mean']:.4f}，范围{group['min']:.4f}至{group['max']:.4f}；首末记录差{group['change']:+.4f}。"
            )
        elif plan.metric != "count":
            distribution = "；".join(
                f"{item['label']}{item['count']}条（{item['ratio']:.1%}）"
                for item in group["distribution"]
            )
            lines.append(f"{label}选项分布：{distribution}。")
    comparison = result["comparison"]
    if comparison and comparison["status"] == "compared":
        if comparison["kind"] == "records":
            lines.append(
                f"比较{'所选两条记录' if plan.record_ids else '所选范围内最近两次记录'}：问卷变化{len(comparison['changes'])}项。"
            )
            lines.append(
                f"同版本研究分数差{comparison['score_delta']:+.4f}。"
                if comparison["comparable"]
                else "模型版本不同，未计算分数差。"
            )
        else:
            for item in comparison["items"]:
                if "delta" in item:
                    lines.append(
                        f"{label}（{item['version']}）：对照期{item['baseline']:.4f}，报告期{item['report']:.4f}，差{item['delta']:+.4f}。"
                    )
                else:
                    lines.append("分类项目已按选项比例对比，详见对比表。")
    elif comparison:
        lines.append(comparison.get("message", "两期没有可直接比较的同版本有效记录。"))
    lines.append(
        "统计按保存时间和记录次数计算，未记录日期不补零；问卷近30天天数可能重叠，不能累加为实际患病天数。研究分数不是确诊概率，指标变化不代表医学因果。"
    )
    result["summary"] = "\n".join(lines)
    result["processing"] = {
        "mode": "local",
        "external_calls": False,
        "timezone": "Asia/Shanghai",
        "aggregation_unit": "assessment_record",
        "summary_source": "validated_statistics_template",
    }
    return result
