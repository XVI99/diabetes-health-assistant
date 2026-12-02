"""One field contract shared by validation, model input and form rendering."""
# 模块说明：定义一套统一的字段契约（字段规则），同时供三处使用：
# 1. 输入校验 validate_features 2. 模型输入特征名 3. 前端表单渲染 fields_for_form

import math  # 标准库：用于 math.isfinite 判断数值是否有限（排除 NaN/无穷大）

# 特征方案版本号：标识本套字段规则基于 BRFSS 2016 数据集的第一版定义
SCHEMA_VERSION = "brfss16-v1"

# 字段规则表，每项元组含义：name（字段名）, label（中文标签）, minimum（最小值）, maximum（最大值）, integer_only（是否必须整数）
FIELD_RULES = [
    ("HighBP", "高血压记录", 0, 1, True),  # 是否有高血压，0=否 1=是
    ("HighChol", "高胆固醇记录", 0, 1, True),  # 是否有高胆固醇，0=否 1=是
    ("BMI", "BMI", 1, 100, False),  # 身体质量指数，1~100，允许小数
    ("Smoker", "累计吸烟是否至少100支", 0, 1, True),  # 一生吸烟是否满100支，0=否 1=是
    ("Stroke", "中风史", 0, 1, True),  # 是否有中风病史，0=否 1=是
    ("HeartDiseaseorAttack", "冠心病或心肌梗死史", 0, 1, True),  # 是否有冠心病/心梗史，0=否 1=是
    ("PhysActivity", "近30天是否有休闲身体活动", 0, 1, True),  # 近30天是否有运动锻炼，0=否 1=是
    ("HvyAlcoholConsump", "原调查大量饮酒标记", 0, 1, True),  # 是否属于大量饮酒人群，0=否 1=是
    ("NoDocbcCost", "因费用未能就医记录", 0, 1, True),  # 是否曾因费用问题看不起病，0=否 1=是
    ("GenHlth", "总体健康", 1, 5, True),  # 自评总体健康，1=极好 ~ 5=较差
    ("MentHlth", "近30天心理不适天数", 0, 30, True),  # 近30天心理不适天数，0~30
    ("PhysHlth", "近30天身体不适天数", 0, 30, True),  # 近30天身体不适天数，0~30
    ("DiffWalk", "行走困难", 0, 1, True),  # 是否有行走/爬楼困难，0=否 1=是
    ("Age", "原调查年龄组", 1, 13, True),  # 年龄分组编码，1=18–24岁 ~ 13=80岁及以上
    ("Education", "原调查教育分组", 1, 6, True),  # 教育水平分组编码，1=未入学 ~ 6=本科及以上
    ("Income", "原调查美元家庭年收入组", 1, 8, True),  # 家庭年收入分组编码，1=不足1万美元 ~ 8=7.5万美元及以上
]

# 有序分类字段的选项文案：编码从1开始，与 CHOICES 列表下标+1 对应
CHOICES = {
    "Age": [  # 13个年龄组，编码1~13
        "18–24岁",  # 编码1
        "25–29岁",  # 编码2
        "30–34岁",  # 编码3
        "35–39岁",  # 编码4
        "40–44岁",  # 编码5
        "45–49岁",  # 编码6
        "50–54岁",  # 编码7
        "55–59岁",  # 编码8
        "60–64岁",  # 编码9
        "65–69岁",  # 编码10
        "70–74岁",  # 编码11
        "75–79岁",  # 编码12
        "80岁及以上",  # 编码13
    ],
    "GenHlth": ["极好", "很好", "好", "一般", "较差"],  # 总体健康：编码1=极好 ~ 5=较差
    "Education": [  # 教育水平：编码1~6
        "未入学或仅幼儿园",  # 编码1
        "小学至8年级",  # 编码2
        "9–11年级未完成高中",  # 编码3
        "高中毕业或GED",  # 编码4
        "1–3年大学或技术学校",  # 编码5
        "4年及以上大学",  # 编码6
    ],
    "Income": [  # 家庭年收入：编码1~8（美元）
        "少于1万美元",  # 编码1
        "1万至不足1.5万美元",  # 编码2
        "1.5万至不足2万美元",  # 编码3
        "2万至不足2.5万美元",  # 编码4
        "2.5万至不足3.5万美元",  # 编码5
        "3.5万至不足5万美元",  # 编码6
        "5万至不足7.5万美元",  # 编码7
        "7.5万美元及以上",  # 编码8
    ],
}


def feature_names():  # 返回16项特征的名称列表，顺序与训练模型时的特征顺序一致
    names = []  # 收集字段名
    for rule in FIELD_RULES:  # 遍历字段规则表
        names.append(rule[0])  # 取每条规则的第一个元素（字段名）
    return names  # 返回按定义顺序排列的特征名列表


def validate_features(values):  # 校验并规范化用户提交的16项特征值，返回清洗后的字典
    if not isinstance(values, dict):  # 输入必须是字典（JSON对象），否则拒绝
        raise ValueError("features必须是对象")
    if set(values) != set(feature_names()):  # 字段集合必须与规定的16项完全一致（不能多也不能少）
        raise ValueError("必须且只能填写规定的16项字段")
    result = {}  # 存放清洗后的特征值
    for name, label, low, high, integer in FIELD_RULES:  # 逐字段按规则校验
        value = values[name]  # 取出该字段的原始值
        if isinstance(value, bool) or not isinstance(value, (int, float)):  # bool 是 int 子类需显式排除；类型必须是数字
            raise ValueError(label + "必须是数字，不能填写字符串或布尔值")
        if not math.isfinite(value) or not low <= value <= high:  # 排除 NaN/无穷大，且必须落在 [low, high] 区间
            raise ValueError(label + "超出允许范围")
        if integer and value != int(value):  # 整数字段不允许小数（如 1.5 直接报错）
            raise ValueError(label + "必须是整数")
        result[name] = int(value) if integer else float(value)  # 规范化类型：整数项转 int，其余转 float
    return result  # 返回校验通过、类型统一的特征字典


def fields_for_form():  # 生成前端表单所需的字段描述列表（含选项）
    fields = []  # 收集所有字段的表单描述
    for name, label, low, high, integer in FIELD_RULES:  # 遍历字段规则
        options = []  # 该字段的候选选项
        if name in CHOICES:  # 有序分类字段：用 CHOICES 文案生成选项，编码从1开始
            for code, meaning in enumerate(CHOICES[name], start=1):  # enumerate 从1起编：code 对应模型特征值
                options.append({"value": code, "label": meaning})
        elif low == 0 and high == 1:  # 0/1 布尔型字段：固定生成"否/是"两个选项
            options = [{"value": 0, "label": "否"}, {"value": 1, "label": "是"}]
        fields.append({"name": name, "label": label, "low": low, "high": high, "integer": integer, "options": options})  # 汇总该字段全部信息
    return fields  # 返回可供前端直接渲染的字段描述列表


def describe_features(values):  # 将特征数值翻译成人类可读的含义列表（用于展示/报告）
    result = []  # 收集每个字段的可读描述
    for field in fields_for_form():  # 复用表单字段描述（含选项文案）
        value = values[field["name"]]  # 取该字段的数值
        meaning = str(value)  # 默认含义就是数值本身的字符串形式
        for option in field["options"]:  # 在选项中查找与数值匹配的文案
            if option["value"] == value:
                meaning = option["label"]  # 找到则替换为选项标签（如 Stroke=1 -> "是"）
        if field["name"] == "Income":  # 特殊提示：收入编码基于美元，避免误认为人民币
            meaning += "（历史美元家庭年收入，不是人民币）"
        result.append({"name": field["name"], "label": field["label"], "value": value, "meaning": meaning})  # 汇总名称/标签/数值/含义
    return result  # 返回每个字段的名称、标签、数值与中文含义