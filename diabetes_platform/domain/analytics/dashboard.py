"""Aggregate explicitly synthetic daily counts; never label them as patients."""
# 模块说明：聚合"明确标注为合成"的每日筛查统计数据；绝不把这些计数称作"患者人数"。

from datetime import date  # 标准库：把 ISO 日期字符串解析为 date 对象做区间运算

from diabetes_platform.core.errors import AppError  # 项目自定义应用异常（可携带 HTTP 状态码）


def empty_counts():  # 生成一栏"全零计数"：三个统计指标初始都为 0
    return {"screenings": 0, "marked": 0, "followups": 0}  # 筛查人次 / 标记人次 / 随访人次


def add_counts(target, row):  # 把一行统计记录累加进 target（原地修改）
    for name in ("screenings", "marked", "followups"):  # 只累加这三个指标
        target[name] += row[name]  # 对应指标逐一相加


def as_rows(groups):  # 把"标签 -> 计数"的字典转成按标签排序的行数组，方便前端渲染
    result = []  # 收集转换后的行
    for label in sorted(groups):  # 标签排序后遍历，保证输出顺序稳定（日期/渠道/年龄段都按序输出）
        result.append({"label": label, **groups[label]})  # 每行 = {label: 标签, screenings: .., marked: .., followups: ..}
    return result  # 返回行数组


class DashboardService:  # 仪表盘服务：对合成日报数据做多维聚合统计
    def __init__(self, records):  # records：日报记录列表（来自 data/demo_daily.json，每行含 day/channel/age_band/三计数）
        self.records = records  # 保存全部记录，后续按需过滤聚合

    def overview(self, start=None, end=None):  # 总览统计：支持可选日期区间过滤，返回总量/按天/按渠道/按年龄段聚合
        if (start is None) != (end is None):  # 参数校验一：开始与结束日期要么都传、要么都不传，只传一个直接报错
            raise AppError("开始与结束日期必须同时填写", 422)  # 422：请求参数语义错误
        if start is not None and end is not None and not 0 <= (end - start).days < 366:  # 参数校验二：区间长度必须在 [0, 366) 天内（0 天表示同一天，包含结束日期共 367 天封顶）
            raise AppError("日期区间必须为1至366天，包含结束日期", 422)  # 同样按 422 拒绝
        days = []  # 收集数据中实际出现过的日期，用于计算可用区间
        for row in self.records:  # 遍历每条记录
            days.append(row["day"])  # 记下该行的日期字符串
        available = {"start": min(days) if days else None, "end": max(days) if days else None}  # 数据覆盖的最早/最晚日期；无数据时均为 None
        if start is None and days:  # 未指定区间且数据非空：默认统计全部数据（起止 = 数据的实际覆盖范围）
            start = date.fromisoformat(available["start"])  # 把最早日期字符串解析为 date 对象
            end = date.fromisoformat(available["end"])  # 最晚日期同理
        totals = empty_counts()  # 全区间总计，从零开始累加
        daily, channels, ages = {}, {}, {}  # 三个分组桶：按天 / 按渠道 / 按年龄段
        for row in self.records:  # 遍历全部记录做过滤与聚合
            if start is not None and not start.isoformat() <= row["day"] <= end.isoformat():  # 字符串日期按 ISO 格式比较即等价于日期比较；不在区间内的行跳过
                continue
            add_counts(totals, row)  # 累加总计
            for groups, label in ((daily, row["day"]), (channels, row["channel"]), (ages, row["age_band"])):  # 同一行同时归入三个维度
                if label not in groups:  # 该分组首次出现时先建零计数桶
                    groups[label] = empty_counts()
                add_counts(groups[label], row)  # 把该行累加进对应分组
        denominator = totals["marked"]  # 随访率的分母：标记人次
        totals["followup_rate"] = totals["followups"] / denominator if denominator else None  # 随访率 = 随访人次/标记人次；分母为 0 时返回 None（不给假数据）
        return {  # 组装返回结果
            "source": "synthetic_demo",  # 数据来源标识：合成演示数据，前端据此展示免责说明
            "period": {"start": start, "end": end},  # 本次实际统计的区间（含默认推断出的区间）
            "available_period": available,  # 数据实际覆盖的日期范围，供前端选日期参考
            "totals": totals,  # 总计数 + 随访率
            "daily": as_rows(daily),  # 按天聚合的行数组
            "channels": as_rows(channels),  # 按渠道聚合的行数组
            "ages": as_rows(ages),  # 按年龄段聚合的行数组
            "note": "固定合成日报；按人次累计，不是独立患者人数。随访记录比例=随访人次/标记人次，不是队列随访率。",  # 免责声明：人次≠患者数，随访比例≠队列随访率
        }