# 第4阶段实现；对应讲解见 doc/04 阶段教程。
"""A deliberately small metric catalog: cohort counts, never clinical diagnoses."""

FIELDS = {
    "day": "筛查队列日期，YYYY-MM-DD；不是随访完成日期",
    "channel": "筛查来源渠道；同一人重复筛查可能重复计人次",
    "age_band": "导入时已审核的年龄分组标签，不是原问卷Age编码",
    "screenings": "该队列筛查人次，非跨天去重人数",
    "marked": "该队列待复核标记人次，不是确诊或高风险人数",
    "followups": "该队列截至统一data_as_of的已记录随访人次，须不超过marked",
}
METRICS = {
    "screenings": {"label": "筛查人次", "columns": ["screenings"], "expression": "SUM(screenings)", "unit": "人次"},
    "marked": {"label": "待复核标记人次", "columns": ["marked"], "expression": "SUM(marked)", "unit": "人次"},
    "followups": {"label": "随访记录人次", "columns": ["followups"], "expression": "SUM(followups)", "unit": "人次"},
    "mark_rate": {
        "label": "待复核标记比例",
        "columns": ["marked", "screenings"],
        "expression": "1.0 * SUM(marked) / NULLIF(SUM(screenings), 0)",
        "unit": "比例",
    },
    "followup_rate": {
        "label": "随访记录比例",
        "columns": ["followups", "marked"],
        "expression": "1.0 * SUM(followups) / NULLIF(SUM(marked), 0)",
        "unit": "比例",
    },
}


def prune_schema(query, recalled, catalog=None):
    metrics = catalog["metrics"] if catalog else METRICS
    fields = {name: item["meaning"] for name, item in catalog["fields"].items()} if catalog else FIELDS
    required = {"day", *metrics[query.metric]["columns"]}
    if query.group_by != "none":
        required.add(query.group_by)
    if query.channel is not None:
        required.add("channel")
    if query.age_band is not None:
        required.add("age_band")
    return {
        "table": "health_daily",
        "fields": {name: fields[name] for name in sorted(required)},
        "metric": metrics[query.metric],
        "matched_metadata": [{"title": item["title"], "definition": item.get("metadata", {}), "routes": item.get("routes", [])} for item in recalled[:8]],
        "catalog_sha": catalog.get("sha256") if catalog else None,
    }


def expected_sql(query, catalog=None):
    expression = (catalog["metrics"] if catalog else METRICS)[query.metric]["expression"]
    group = "" if query.group_by == "none" else query.group_by
    selected = f"{group} AS label, " if group else ""
    sql = f"SELECT {selected}{expression} AS value FROM health_daily WHERE day >= :start AND day <= :end"
    parameters = {"start": query.start.isoformat(), "end": query.end.isoformat()}
    for field in ("channel", "age_band"):
        value = getattr(query, field)
        if value is not None:
            sql += f" AND {field} = :{field}"
            parameters[field] = value
    if group:
        sql += f" GROUP BY {group}"
        sql += " ORDER BY value DESC, label ASC" if query.order == "value_desc" else " ORDER BY label ASC"
    return sql + " LIMIT 200", parameters
