# 第5阶段实现；对应讲解见 doc/05 阶段教程。
"""Exact statistical decompositions; contributions are not medical causes."""

from fractions import Fraction
from itertools import permutations
from math import fsum, isfinite, prod

from diabetes_platform.core.errors import AppError


def require(condition, message):
    if not condition:
        raise AppError(message, 422)


def additive(before, after):
    require(set(before) == set(after), "两期分组不完整一致，不能把缺失自动当0")
    require(bool(before), "没有可分解的分组")
    return (
        sum(before.values(), Fraction()),
        sum(after.values(), Fraction()),
        {label: after[label] - before[label] for label in before},
        {"pruned_factors": []},
    )


def kitagawa(before_n, before_d, after_n, after_d):
    labels = set(before_n)
    require(bool(labels) and labels == set(before_d) == set(after_n) == set(after_d), "两期分子分母分组不一致或为空")
    require(
        all(before_d[k] > 0 and after_d[k] > 0 for k in labels), "部分分组分母为0，组内比率反事实不确定，未强行分配贡献"
    )
    require(
        all(0 <= before_n[k] <= before_d[k] and 0 <= after_n[k] <= after_d[k] for k in labels),
        "分子必须在0至同组分母之间",
    )
    da, db = sum(before_d.values(), Fraction()), sum(after_d.values(), Fraction())
    rows = {}
    for label in sorted(labels):
        wa, wb = before_d[label] / da, after_d[label] / db
        ra, rb = before_n[label] / before_d[label], after_n[label] / after_d[label]
        rows[label + " · 组内比例变化"] = (wa + wb) / 2 * (rb - ra)
        rows[label + " · 分母构成变化"] = (ra + rb) / 2 * (wb - wa)
    return sum(before_n.values(), Fraction()) / da, sum(after_n.values(), Fraction()) / db, rows, {"pruned_factors": []}


def product_shapley(before, after):
    require(set(before) == set(after) and 1 <= len(before) <= 6, "乘积因素必须一一对应且最多6个")
    factors = [name for name in before if before[name] != after[name]]
    unchanged = [name for name in before if name not in factors]
    contributions = {name: Fraction() for name in factors}
    orders = list(permutations(factors))
    for order in orders:
        current = dict(before)
        previous = prod(current.values())
        for name in order:
            current[name] = after[name]
            value = prod(current.values())
            contributions[name] += (value - previous) / len(orders)
            previous = value
    return (
        prod(before.values()),
        prod(after.values()),
        contributions,
        {
            "pruned_factors": unchanged,
            "permutations": len(orders),
            "factors": [
                {"label": name, "baseline": float(before[name]), "report": float(after[name])} for name in before
            ],
        },
    )


def followup_product(before, after):
    for values in (before, after):
        require(set(values) == {"screenings", "marked", "followups"}, "随访乘积需要三项同队列计数")
        require(values["screenings"] > 0 and values["marked"] > 0, "筛查或标记为0时比例因素未定义")
        require(0 <= values["followups"] <= values["marked"] <= values["screenings"], "同队列计数关系不成立")

    def factors(values):
        return {
            "筛查人次": values["screenings"],
            "待复核标记比例": values["marked"] / values["screenings"],
            "随访记录比例": values["followups"] / values["marked"],
        }

    return product_shapley(factors(before), factors(after))


def finalized(before, after, rows, details, top_k):
    delta = after - before
    require(sum(rows.values(), Fraction()) == delta, "贡献合计无法与总变化精确对账")
    ranked = sorted(rows.items(), key=lambda row: (-abs(row[1]), row[0]))
    nonzero = [row for row in ranked if row[1] != 0]
    shown = nonzero[:top_k]
    rest = nonzero[top_k:]
    if rest:
        shown.append(("其余贡献合计", sum((value for _, value in rest), Fraction())))
    values = [float(before), float(after), float(delta), *(float(value) for value in rows.values())]
    require(all(isfinite(value) for value in values), "计算结果出现非法数值")
    return {
        "baseline": float(before),
        "report": float(after),
        "delta": float(delta),
        "contributions": [{"label": label, "value": float(value)} for label, value in shown],
        "all_contributions": [{"label": label, "value": float(value)} for label, value in ranked],
        "reconciliation": {
            "exact_rational": True,
            "total_contribution": float(sum(rows.values(), Fraction())),
            "display_residual": float(delta) - fsum(float(value) for _, value in shown),
        },
        "pruning": {"top_k": top_k, "combined_items": len(rest), "zero_items": len(rows) - len(nonzero)},
        **details,
    }
