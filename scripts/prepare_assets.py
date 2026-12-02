"""Prepare trusted model files and clearly synthetic dashboard data."""
# 模块说明：准备两类资产——1. 把可信的模型文件复制到项目 artifacts 目录；2. 生成合成（非真实）的仪表盘日报数据。

import argparse  # 标准库：解析命令行参数（--source）
import json  # 标准库：把生成的数据序列化为 JSON 文件
import random  # 标准库：用固定随机种子生成可复现的伪随机数
import shutil  # 标准库：复制文件（copy2 会保留元数据）
from datetime import date, timedelta  # 标准库：按天推算日期
from pathlib import Path  # 标准库：路径操作

# 定位项目根目录：脚本位于 scripts/ 下，向上退 1 级即项目根
ROOT = Path(__file__).resolve().parents[1]


def main():  # 主流程：复制模型文件 + 生成合成日报
    parser = argparse.ArgumentParser()  # 创建命令行参数解析器
    parser.add_argument("--source", type=Path, required=True)  # 必填参数：可信模型文件所在目录
    args = parser.parse_args()  # 解析命令行，得到 args.source
    destination = ROOT / "artifacts" / "predictor"  # 目标目录：项目根下 artifacts/predictor（运行时加载模型的路径）
    destination.mkdir(parents=True, exist_ok=True)  # 递归创建目标目录，已存在也不报错
    for name in ("model.joblib", "metadata.json", "manifest.json"):  # 需要复制的三个模型资产：模型本体、元数据、清单（校验用）
        source = args.source / name  # 源文件完整路径
        target = destination / name  # 目标文件完整路径
        if not source.is_file():  # 源文件必须存在，缺一个就中止，保证不会部署残缺资产
            raise FileNotFoundError("可信模型文件不存在：" + str(source))
        if not target.exists():  # 目标不存在才复制；已存在则跳过，避免覆盖已有部署
            shutil.copy2(source, target)
    rng = random.Random(20261020)  # 创建独立随机数生成器，固定种子保证每次生成的合成数据完全一致（可复现）
    rows = []  # 收集合成的每日统计行
    for offset in range(14):  # 生成 2026-10-01 起连续 14 天的数据
        day = (date(2026, 10, 1) + timedelta(days=offset)).isoformat()  # 基准日加偏移天数，格式化为 "YYYY-MM-DD"
        for channel in ("社区", "线上", "门诊"):  # 三个筛查渠道
            for age_band in ("18–39岁", "40–59岁", "60岁及以上"):  # 三个年龄段
                screenings = rng.randint(30, 90)  # 当日该渠道/年龄段组合的筛查人数：30~90 随机
                marked = rng.randint(3, 12)  # 其中被标记（风险提示）的人数：3~12 随机
                followups = rng.randint(0, marked)  # 已完成随访的人数：0~marked，保证不超过被标记人数
                rows.append(  # 组装一行统计记录
                    {
                        "day": day,  # 日期
                        "channel": channel,  # 渠道
                        "age_band": age_band,  # 年龄段
                        "screenings": screenings,  # 筛查人数
                        "marked": marked,  # 标记人数
                        "followups": followups,  # 随访人数
                    }
                )
    target = ROOT / "data" / "demo_daily.json"  # 合成日报的输出路径：data/demo_daily.json（demo 模式仪表盘数据源）
    target.parent.mkdir(parents=True, exist_ok=True)  # 确保 data 目录存在
    if not target.exists():  # 同样幂等：已存在则不覆盖，保证重新执行不改变既有数据
        # ensure_ascii=False 让中文原样输出；indent=2 格式化便于阅读；utf-8 编码写盘
        target.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("模型文件与固定合成日报已准备；原项目文件没有修改。")  # 提示完成，并强调没有改动原项目文件


if __name__ == "__main__":  # 仅在直接运行本脚本时执行 main，被 import 时不执行
    main()