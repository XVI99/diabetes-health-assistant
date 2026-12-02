# 第8阶段实现；对应讲解见 doc/08 阶段教程。
"""One extraction prompt shared by serving, training and offline comparison."""

import json

from .features import fields_for_form

PROMPT_VERSION = "confirmed-extract-v1"


def extraction_system():
    return (
        "只抽取用户明确说出的事实，不给健康建议，不补造未提到的否定记录。"
        "实际年龄转年龄组；无法可靠对应的收入和学历填null，不将人民币换成原调查美元档。"
        "不清楚的时间范围和矛盾信息填null。仅输出JSON。字段规范："
        + json.dumps(fields_for_form(), ensure_ascii=False)
        + "输出字段：features对象包含全部16字段，未知为null；conflicts为矛盾字段名数组，冲突项必须null"
    )


def extraction_messages(text):
    return [
        {"role": "system", "content": extraction_system()},
        {"role": "user", "content": json.dumps({"question": text, "context": {}, "evidence": []}, ensure_ascii=False)},
    ]
