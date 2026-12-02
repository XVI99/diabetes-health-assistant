# 模块说明：自由文本 -> 问卷特征的抽取领域服务。模型输出候选特征后，在这里做第二轮严格校验，
# 把"模型的抽取结果"安全地变成"可让用户核对的候选问卷"，绝不直接当确认问卷用。

import math  # 标准库：isfinite 判断数值有限（排除 NaN/无穷大）

from diabetes_platform.core.errors import ModelUnavailable  # 项目自定义异常：模型不可用/输出不合格

from .features import FIELD_RULES, feature_names  # 领域字段规则（名称/标签/范围/整数）与16项特征名列表


def validate_candidate(candidate):  # 校验模型抽取的候选结果：结构、字段齐全性、取值范围、冲突一致性四道关
    if not isinstance(candidate, dict) or set(candidate) != {"features", "conflicts"}:  # 第一关：必须是字典且恰好只有 features/conflicts 两个键
        raise ModelUnavailable("字段抽取结果结构错误")  # 多键/少键/类型不对都拒收
    values, conflicts = candidate["features"], candidate["conflicts"]  # 拆出特征值表与冲突字段名列表
    if not isinstance(values, dict) or set(values) != set(feature_names()):  # 第二关：features 必须是字典且恰好16项（一项不多一项不少）
        raise ModelUnavailable("抽取结果必须包含全部16项，未知项为null")  # 未提及的字段也必须显式为 null，不许缺键
    if not isinstance(conflicts, list) or any(not isinstance(name, str) for name in conflicts):  # 第三关：conflicts 必须是字符串列表
        raise ModelUnavailable("冲突字段格式错误")  # 元素类型不对即拒收
    if len(set(conflicts)) != len(conflicts) or set(conflicts) - set(feature_names()):  # 冲突字段不能重复，且必须是16项之一
        raise ModelUnavailable("冲突字段未知或重复")  # 出现未知字段名或重复名都拒收
    result, missing = {}, []  # result：清洗后的特征值表；missing：值为 null 的未知字段名收集
    for name, label, low, high, integer in FIELD_RULES:  # 第四关：逐字段按领域规则校验取值
        value = values[name]  # 取该字段候选值
        if value is None:  # null = 用户没提到
            missing.append(name)  # 记入缺失列表
            result[name] = None  # 保持 null，绝不补 0/默认值
            continue  # 继续下一字段
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):  # bool 显式排除（int 子类陷阱）；类型必须数字且有限
            raise ModelUnavailable("抽取字段不是有效数值")  # 字符串/布尔/NaN/无穷大都拒收
        if not low <= value <= high or (integer and value != int(value)):  # 必须落在 [low, high]；整数字段不允许小数
            raise ModelUnavailable("抽取字段超出约定范围")  # 越界/非整数即拒收
        result[name] = int(value) if integer else float(value)  # 规范化类型：整数字段转 int，其余转 float
    if any(result[name] is not None for name in conflicts):  # 一致性关：声明为冲突的字段却带了数值——矛盾（冲突项必须 null 待用户核对）
        raise ModelUnavailable("存在冲突的字段必须为null，等待用户核对")  # 拒收：模型自相矛盾
    return {  # 全部校验通过，组装候选结果
        "status": "needs_clarification" if missing else "complete",  # 有 null 字段 -> 需要用户补充澄清；全齐 -> 完整
        "features": result,  # 清洗后的特征表（null 原样保留）
        "missing_fields": missing,  # 缺失字段名列表，前端据此让用户补填
        "conflicts": conflicts,  # 冲突字段名列表，前端高亮提示用户核对
        "notice": "候选信息不等于确认问卷；未知项不补0，不自动提交预测。",  # 免责：候选须用户确认，未知项不脑补，不自动跑预测
    }


class ExtractionService:  # 抽取服务：组合网关调用与候选校验
    def __init__(self, gateway):  # 依赖注入：gateway=LLMGateway（extract 任务的调用方）
        self.gateway = gateway  # 保存网关引用

    async def extract(self, text):  # 从自由文本抽取候选特征（如"我45岁有高血压"）
        try:
            candidate = await self.gateway.generate("extract", text, {}, [])  # 调网关：extract 任务、无背景、无证据（抽取靠用户文本，不需要知识库）；返回 ExtractionContent 校验后的字典
            return validate_candidate(candidate)  # 再过本模块的领域校验（结构/齐全/范围/冲突四关），返回带状态的候选结果
        except ModelUnavailable as error:  # 模型未启用/超时/输出不合格（网关与校验器抛的都是这个异常）
            return {"status": "unavailable", "message": str(error)}  # 降级返回：不抛给路由，由前端提示用户改用手动填写