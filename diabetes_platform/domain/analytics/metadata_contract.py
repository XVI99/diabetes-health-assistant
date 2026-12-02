"""Approved diabetes aggregate definitions and reviewable dimension aliases."""

import hashlib
import json
import re
import unicodedata

from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.catalog import FIELDS, METRICS

FIELD_ALIASES = {
    "day": ["日期", "每日", "筛查日期"],
    "channel": ["渠道", "来源", "筛查渠道"],
    "age_band": ["年龄组", "年龄段", "年龄分组"],
    "screenings": ["筛查量", "测评人次", "筛查人次"],
    "marked": ["待复核", "标记人次"],
    "followups": ["随访量", "随访人次"],
}
VALUE_ALIASES = {
    "channel": {
        "社区": ["社区筛查", "社区渠道", "社区卫生服务"],
        "门诊": ["门诊筛查", "门诊渠道"],
        "线上": ["线上自测", "线上测评", "网络筛查"],
    },
    "age_band": {
        "18–39岁": ["18到39岁", "18至39岁"],
        "40–59岁": ["40到59岁", "40至59岁"],
        "60岁及以上": ["60岁及以上人群", "60岁及以上组", "60+岁"],
    },
}


def default_catalog(values=None):
    return {
        "table": {
            "name": "health_daily",
            "label": "糖尿病筛查队列汇总",
            "description": "按队列日期、渠道和年龄组汇总；随访截至统一统计日",
            "grain": ["day", "channel", "age_band"],
        },
        "fields": {
            name: {
                "meaning": meaning,
                "aliases": FIELD_ALIASES[name],
                "data_type": "integer"
                if name in {"screenings", "marked", "followups"}
                else "string",
                "role": "dimension"
                if name in {"day", "channel", "age_band"}
                else "measure",
            }
            for name, meaning in FIELDS.items()
        },
        "metrics": {
            name: {**item, "aliases": [item["label"], *FIELD_ALIASES.get(name, [])]}
            for name, item in METRICS.items()
        },
        "values": [
            {
                "field": field,
                "value": value,
                "aliases": VALUE_ALIASES.get(field, {}).get(value, []),
            }
            for field, items in sorted((values or {}).items())
            for value in sorted(items)
        ],
    }


def catalog_hash(catalog):
    return hashlib.sha256(
        json.dumps(
            catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def validate_catalog(catalog):
    # The DB is the runtime source of descriptions/aliases. Executable expressions
    # still belong to the reviewed SQL allow-list, never arbitrary DB strings.
    if (
        catalog["table"]["name"] != "health_daily"
        or set(catalog["fields"]) != set(FIELDS)
        or set(catalog["metrics"]) != set(METRICS)
    ):
        raise AppError("元数据目录与已审核业务表不一致", 409)
    for name, metric in catalog["metrics"].items():
        if any(
            metric[key] != METRICS[name][key]
            for key in ("columns", "expression", "unit")
        ):
            raise AppError("指标表达式尚未通过代码与SQL白名单审核", 409)
    for item in catalog["values"]:
        if item["field"] not in {"channel", "age_band"} or not item["value"]:
            raise AppError("维度值目录格式错误", 409)
    return catalog


def normalize(text):
    return (
        re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())
        .replace("–", "-")
        .replace("—", "-")
    )


def exact_dimension_matches(question, records):
    normalized = normalize(question)
    result = []
    for item in records:
        aliases = [item["value"], *item.get("aliases", [])]
        matched, negated = [], False
        for alias in aliases:
            needle = normalize(alias)
            # English/numeric labels require boundaries: '60' must not match 160.
            pattern = re.escape(needle)
            if needle and needle[0].isascii() and needle[0].isalnum():
                pattern = r"(?<![a-z0-9])" + pattern
            if needle and needle[-1].isascii() and needle[-1].isalnum():
                pattern += r"(?![a-z0-9])"
            for match in re.finditer(pattern, normalized) if needle else []:
                matched.append(alias)
                before = normalized[max(0, match.start() - 14) : match.start()]
                after = normalized[match.end() : match.end() + 8]
                negated = negated or bool(
                    re.search(
                        r"(?:排除|除去|不含|不包括|不包含|不是|非|不要统计|不要|不统计|不计入|不看|除了)(?:来自|渠道为|渠道是|渠道|年龄组为|年龄组|的)?$",
                        before,
                    )
                    or re.match(r"(?:渠道|年龄组)?(?:以外|之外|除外)", after)
                )
        if matched:
            result.append(
                {
                    **item,
                    "matched_aliases": matched,
                    "method": "sql_catalog_exact_alias",
                    "negated": negated,
                }
            )
    return result
