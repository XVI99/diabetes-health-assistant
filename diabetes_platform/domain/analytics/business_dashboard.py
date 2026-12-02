# 第5阶段实现；对应讲解见 doc/05 阶段教程。
"""One applied scope and one source snapshot for every business dashboard panel."""

import asyncio
from datetime import datetime, timezone

from diabetes_platform.core.errors import AppError

COUNTS = ("screenings", "marked", "followups")


class BusinessDashboardService:
    def __init__(self, data_agent, repository):
        self.data_agent, self.repository = data_agent, repository

    async def overview(self, request):
        jobs = [
            (group, metric, request.plan(metric, group))
            for group in ("none", "day", "channel", "age_band")
            for metric in COUNTS
        ]
        results = await asyncio.gather(
            *(self.data_agent.run_confirmed(query) for _, _, query in jobs)
        )
        source = results[0]["source"]
        if any(result["source"] != source for result in results):
            raise AppError("图表组件来自不同快照，请重新刷新", 409)
        buckets = {group: {} for group in ("none", "day", "channel", "age_band")}
        for (group, metric, _), result in zip(jobs, results):
            buckets[group][metric] = {
                str(row.get("label", "全部")): row["value"] for row in result["rows"]
            }

        def grouped(group):
            metrics = buckets[group]
            labels = set(metrics["screenings"])
            if any(set(metrics[name]) != labels for name in COUNTS):
                raise AppError("图表分组范围不一致", 503)
            rows = []
            for label in sorted(labels):
                values = {name: metrics[name][label] for name in COUNTS}
                if any(value is None for value in values.values()):
                    raise AppError("图表分组计数不完整", 503)
                rows.append({"label": label, **values})
            return rows

        totals = {name: buckets["none"][name].get("全部") for name in COUNTS}
        daily, channels, ages = grouped("day"), grouped("channel"), grouped("age_band")
        no_data = all(value is None for value in totals.values())
        if not no_data:
            for rows in (daily, channels, ages):
                if any(
                    sum(row[name] for row in rows) != totals[name] for name in COUNTS
                ):
                    raise AppError("图表加总与指标卡不一致", 503)
        denominator = totals["marked"]
        totals["followup_rate"] = (
            totals["followups"] / denominator if denominator else None
        )
        coverage = await self.repository.acoverage(request.channel, request.age_band)
        if await self.repository.ainfo() != source:
            raise AppError("快照已变化，请重新刷新整屏", 409)
        return {
            "status": "no_data" if no_data else "completed",
            "source": source["source"],
            "source_details": source,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "period": {
                "start": request.start.isoformat(),
                "end": request.end.isoformat(),
            },
            "filters": {"channel": request.channel, "age_band": request.age_band},
            "available_period": coverage,
            "totals": totals,
            "daily": daily,
            "channels": channels,
            "ages": ages,
            "note": "按同一筛查队列截至统一截止日的已导入记录汇总；所有图表用同一筛选和快照。缺失日期不自动补0，统计贡献不代表医学因果。",
        }
