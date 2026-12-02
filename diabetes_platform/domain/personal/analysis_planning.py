"""Local Chinese intent compiler: unsupported/ambiguous questions never become SQL."""

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from diabetes_platform.domain.health.features import FIELD_RULES
from diabetes_platform.schemas.personal_analytics import PersonalAnalysisPlan

METRIC_LABELS = {name: label for name, label, *_ in FIELD_RULES}
METRIC_LABELS.update(score="研究模型分数", count="有效测评记录数")
NUMERIC = {"score", "BMI", "MentHlth", "PhysHlth"}
ALIASES = {
    "score": ["模型分数", "测评分数", "风险分数", "预测分数", "研究分数", "评分"],
    "count": ["测评次数", "记录数量", "记录数", "多少次", "几次"],
    "BMI": ["bmi", "身体质量指数"],
    "HighBP": ["高血压"],
    "HighChol": ["高胆固醇"],
    "Smoker": ["吸烟"],
    "Stroke": ["中风"],
    "HeartDiseaseorAttack": ["冠心病", "心肌梗死"],
    "PhysActivity": ["身体活动", "运动记录", "运动情况", "运动"],
    "HvyAlcoholConsump": ["饮酒"],
    "NoDocbcCost": ["费用未能就医"],
    "GenHlth": ["总体健康"],
    "MentHlth": ["心理不适", "心理健康天数"],
    "PhysHlth": ["身体不适", "身体健康天数"],
    "DiffWalk": ["行走困难"],
    "Age": ["年龄组", "年龄分组"],
    "Education": ["教育"],
    "Income": ["收入"],
}


def today_shanghai():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def month_range(today, previous=False):
    first = today.replace(day=1)
    if previous:
        last = first - timedelta(days=1)
        return last.replace(day=1), last
    return first, today


def clarify(message):
    return {
        "status": "needs_clarification",
        "message": message,
        "examples": [
            "最近30天的测评记录",
            "最近一个月BMI趋势，按周统计",
            "本月和上月的模型分数对比",
            "为什么最近两次测评分数变了？",
        ],
    }


def plan_question(question, today=None):
    today = today or today_shanghai()
    text = question.lower().strip()
    if re.search(
        r"所有用户|其他用户|别人的|他人的|用户id|user_id|\b(select|delete|drop|update|insert|union)\b",
        text,
    ):
        return clarify(
            "这里只能查询本人记录，请描述自己的测评指标和日期，不接受SQL或其他用户标识。"
        )
    if re.search(
        r"删除|修改|更新|清空|大于|小于|超过|低于|[<>]|累计.*天数|天数.*累计|最近三次|最近3次",
        text,
    ):
        return clarify(
            "当前支持按日期查询、单指标统计、趋势与两次/两期对比；不支持写操作、数值条件筛选或累计重叠问卷天数，请在下方确认支持的条件。"
        )
    if any(
        word in text
        for word in ["血糖", "糖化", "体重", "身高", "饮食", "步数", "血压值"]
    ):
        return clarify(
            "当前数据来自已保存的16项问卷及研究模型分数，没有血糖、糖化、体重、饮食或步数记录；请改查已有指标。"
        )
    metrics = [
        metric
        for metric, aliases in ALIASES.items()
        if any(alias in text for alias in aliases)
    ]
    if len(metrics) > 1:
        return clarify("本次请先选择一个指标，多个指标可以分别查询。")
    metric = metrics[0] if metrics else "score"
    action = "summary"
    if any(word in text for word in ["趋势", "折线", "曲线", "按天", "按周", "按月"]):
        action = "trend"
    if any(word in text for word in ["比较", "对比", "相比", "为什么", "为何", "原因"]):
        action = "compare"
    if (
        any(word in text for word in ["记录", "历史"])
        and not metrics
        and action == "summary"
    ):
        action = "records"
    if (
        not metrics
        and action != "records"
        and not any(word in text for word in ["测评", "分数", "评分"])
    ):
        return clarify(
            "请说明要查看BMI、模型分数、测评次数，还是其他已记录的问卷项目。"
        )
    group = "week" if "按周" in text else "month" if "按月" in text else "day"
    baseline_start = baseline_end = None
    if ("本月" in text or "这个月" in text) and ("上月" in text or "上个月" in text):
        action = "compare"
        start, end = month_range(today)
        baseline_start, baseline_end = month_range(today, True)
    elif ("本周" in text or "这周" in text) and "上周" in text:
        action = "compare"
        start, end = today - timedelta(days=today.weekday()), today
        baseline_start, baseline_end = (
            start - timedelta(days=7),
            start - timedelta(days=1),
        )
    else:
        dates = re.findall(r"\d{4}-\d{2}-\d{2}", text)
        if dates:
            if len(dates) != 2:
                return clarify("请同时给出开始和结束日期，例如2026-10-01至2026-10-20。")
            try:
                start, end = [date.fromisoformat(item) for item in dates]
            except ValueError:
                return clarify("日期无效，请使用真实的YYYY-MM-DD日期。")
        elif "上个月" in text or "上月" in text:
            start, end = month_range(today, True)
        elif "本月" in text or "这个月" in text:
            start, end = month_range(today)
        elif "上周" in text:
            monday = today - timedelta(days=today.weekday())
            start, end = monday - timedelta(days=7), monday - timedelta(days=1)
        elif "本周" in text or "这周" in text:
            start, end = today - timedelta(days=today.weekday()), today
        elif "今天" in text:
            start = end = today
        else:
            match = re.search(r"(?:最近|近|过去)\s*(\d+)\s*天", text)
            days = (
                int(match[1])
                if match
                else 30
                if re.search(r"最近一个月|近一个月|近一月|最近30天", text)
                else 7
                if re.search(r"近一周|最近一周|近七天|最近七天", text)
                else None
            )
            if days is None and re.search(r"最近两次|最近2次|上次|上一次", text):
                # Explicitly disclose the bounded window; never silently scan all history.
                days = 366
            if days is None:
                return clarify(
                    "请补充日期范围，例如最近30天、本月或2026-10-01至2026-10-20。"
                )
            if not 1 <= days <= 366:
                return clarify("单次查询范围为1至366天，请缩小日期范围。")
            start, end = today - timedelta(days=days - 1), today
    try:
        plan = PersonalAnalysisPlan(
            action=action,
            metric=metric,
            start=start,
            end=end,
            baseline_start=baseline_start,
            baseline_end=baseline_end,
            group_by=group,
            explain=action == "compare"
            and any(word in text for word in ["为什么", "为何", "原因", "贡献"]),
        )
    except ValueError:
        return clarify("日期或对比范围不合法，请使用最多366天且互不重叠的两个时间段。")
    return {
        "status": "planned",
        "plan": plan.model_dump(mode="json"),
        "message": "本地规则解析；可核对并修改条件。按记录保存时间、上海时区统计；未指定模型时按版本分别分析。",
    }
