# 第5阶段实现；对应讲解见 doc/05 阶段教程。
from fractions import Fraction as F

import pytest
from diabetes_platform.core.errors import AppError
from diabetes_platform.domain.analytics.decompositions import additive, finalized, followup_product, kitagawa


def test_additive_pruning_preserves_negative_remainder():
    values = additive({"a": F(5), "b": F(3)}, {"a": F(4), "b": F(8)})
    result = finalized(*values[:3], values[3], 1)
    assert result["delta"] == 4 and result["contributions"] == [
        {"label": "b", "value": 5.0},
        {"label": "其余贡献合计", "value": -1.0},
    ]
    assert result["reconciliation"]["exact_rational"]
    with pytest.raises(AppError):
        additive({"a": F(1)}, {"b": F(1)})


def test_kitagawa_exact_ratio_and_zero_denominator_boundary():
    before, after, rows, _ = kitagawa(
        {"a": F(10), "b": F(1)}, {"a": F(20), "b": F(10)}, {"a": F(12), "b": F(3)}, {"a": F(20), "b": F(15)}
    )
    assert before == F(11, 30) and after == F(3, 7)
    assert sum(rows.values(), F()) == F(13, 210)
    with pytest.raises(AppError):
        kitagawa({"a": F(0)}, {"a": F(0)}, {"a": F(1)}, {"a": F(1)})


def test_followup_product_shapley_and_unchanged_factor_pruning():
    a = {"screenings": F(100), "marked": F(20), "followups": F(10)}
    b = {"screenings": F(120), "marked": F(36), "followups": F(18)}
    before, after, rows, details = followup_product(a, b)
    assert (before, after) == (F(10), F(18))
    assert rows == {"筛查人次": F(5, 2), "待复核标记比例": F(11, 2)}
    assert details["pruned_factors"] == ["随访记录比例"]
    same = followup_product(a, a)
    assert same[2] == {} and finalized(*same[:3], same[3], 6)["delta"] == 0
    with pytest.raises(AppError):
        followup_product({"screenings": F(0), "marked": F(0), "followups": F(0)}, b)
