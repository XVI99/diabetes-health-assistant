"""Question-only planning with explicit ambiguity instead of silent simplification."""

import calendar
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from diabetes_platform.schemas.analytics import AnalyticsQuery, QueryIntent


def relative_period(question, today):
    explicit = re.findall(r"\d{4}-\d{2}-\d{2}", question)
    if len(explicit) in (1, 2):
        return date.fromisoformat(explicit[0]), date.fromisoformat(explicit[-1])
    match = re.search(
        r"(\d{4})年(\d{1,2})月(?:(\d{1,2})[日号]?)?(?:至|到|[-–])?(?:(\d{1,2})[日号])?",
        question,
    )
    if match:
        year, month = int(match[1]), int(match[2])
        return date(year, month, int(match[3] or 1)), date(
            year,
            month,
            int(match[4] or match[3] or calendar.monthrange(year, month)[1]),
        )
    first = today.replace(day=1)
    if "上月" in question or "上个月" in question:
        end = first - timedelta(days=1)
        return end.replace(day=1), end
    if "本月" in question or "这个月" in question:
        return first, today
    match = re.search(r"(?:最近|近)(\d{1,3})天", question)
    if match:
        return today - timedelta(days=int(match[1]) - 1), today
    if "昨天" in question:
        return today - timedelta(days=1), today - timedelta(days=1)
    if "今天" in question:
        return today, today
    return None, None


async def draft_query(request, repository, metadata, gateway, mode):
    # A supplied reference_date is a visible reproducibility input, never an
    # implicit substitution of the data's last date for the real calendar.
    today = request.reference_date or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    values = await repository.avalues()
    catalog = await repository.acatalog()
    db = await repository.adb_info()
    await metadata.ensure_current()
    question = request.question
    issues = []
    for expression, message in [
        (
            r"排除|不包括|不包含|不含|以外|之外|除了|非社区|非门诊",
            "当前只支持等值筛选，请明确需要查询的渠道或年龄组",
        ),
        (
            r"确诊率|患病率|治愈率|治疗效果|患病原因|患者姓名|身份证|手机号|个人问卷|密码|处方|用药剂量",
            "这个问题不属于已审核的筛查队列汇总指标",
        ),
        (
            r"环比|同比|归因|为什么|下降原因|去重|中位数|排名|前\d|top\s*\d|不低于|大于|小于|每周|按周|每月|按月|按性别",
            "该查询方式需要另外的指标或分析流程，请选择已支持的单指标汇总",
        ),
        (
            r"地区|医院|卫生站|华北|华南|华东|华中|省份|城市",
            "当前汇总数据仅包含已审核渠道和年龄组，没有所提到的区域或机构维度",
        ),
    ]:
        if re.search(expression, question, re.I):
            issues.append(message)
    matches = metadata.align(question, {}, strict=False)
    if matches["ambiguous"]:
        issues.append("问题包含多个筛选取值，请选择单个取值或明确按该维度分组")
    try:
        start, end = relative_period(question, today)
    except ValueError:
        start, end = None, None
        issues.append("日期不合法，请明确起止日期")
    metric_matches = []
    for name, metric in catalog["metrics"].items():
        aliases = [metric["label"], *metric.get("aliases", [])]
        if name == "followup_rate":
            aliases += ["随访比例", "随访率"]
        if name == "mark_rate":
            aliases += ["标记比例", "待复核比例"]
        if any(alias and alias in question for alias in aliases):
            metric_matches.append(name)
    # A rate name contains its numerator name. Prefer only that explicitly named
    # rate; genuinely separate indicators remain an ambiguity.
    if "followup_rate" in metric_matches:
        metric_matches = [m for m in metric_matches if m != "followups"]
    if "mark_rate" in metric_matches:
        metric_matches = [m for m in metric_matches if m != "marked"]
    if len(metric_matches) > 1:
        issues.append("本次支持一个指标，请分别查询多个指标")
    group = "none"
    grouping = {
        "channel": r"按渠道|各渠道|不同渠道",
        "age_band": r"按年龄|各年龄|不同年龄",
        "day": r"按天|每天|每日|逐日",
    }
    groups = [
        name for name, pattern in grouping.items() if re.search(pattern, question)
    ]
    if len(groups) > 1:
        issues.append("本次支持一个分组维度")
    elif groups:
        group = groups[0]
    intent = QueryIntent(
        metric=metric_matches[0] if len(metric_matches) == 1 else None,
        start=start,
        end=end,
        group_by=group,
        **matches["selected"],
    )
    origin = "rules_without_llm"
    if mode == "live" and not issues:
        content = await gateway.generate(
            "query_plan",
            question,
            {
                "reference_date": today.isoformat(),
                "values": values,
                "metrics": catalog["metrics"],
                "db_info": db,
            },
            [],
        )
        intent = QueryIntent.model_validate(content)
        origin = "live_qwen_structured_plan"
        issues.extend(intent.ambiguities)
        # Explicit date/metric language is authoritative over a model rewrite.
        if start and end and (intent.start, intent.end) != (start, end):
            issues.append("模型提取的日期与问题中的明确日期不一致，请手工核对")
        if len(metric_matches) == 1 and intent.metric != metric_matches[0]:
            issues.append("模型提取的指标与明确指标名称不一致")
        if groups and intent.group_by != group:
            issues.append("模型提取的分组与明确分组不一致")
    if not intent.metric:
        issues.append("请指定筛查人次、标记人次、随访人次、标记比例或随访比例")
    if not intent.start or not intent.end:
        issues.append("请提供日期范围，例如本月、最近7天或明确起止日期")
    for field in ("channel", "age_band"):
        value = getattr(intent, field)
        if value is not None and value not in values[field]:
            issues.append("提取的筛选值不在已审核目录中")
        if matches["selected"].get(field) != value:
            if value is not None or field in matches["selected"]:
                issues.append("模型筛选与问题中明确提及的目录取值不一致")
    plan = None
    if not issues:
        try:
            plan = AnalyticsQuery(
                question=question,
                start=intent.start,
                end=intent.end,
                metric=intent.metric,
                group_by=intent.group_by,
                channel=intent.channel,
                age_band=intent.age_band,
                order=intent.order,
                metadata_method=request.metadata_method,
                layout="warehouse",
                enhance_retrieval=True,
            ).model_dump(mode="json")
        except ValidationError:
            issues.append("日期范围应从早到晚且最多93天，请缩小范围")
    return {
        "status": "needs_clarification" if issues else "ready_for_confirmation",
        "plan": plan,
        "questions": list(dict.fromkeys(issues)),
        "origin": origin,
        "reference_date": today.isoformat(),
        "db_info": db,
        "notice": "随访按筛查队列日期分组，截至统一统计日累计；标记与模型分数均不代表临床诊断。",
    }
