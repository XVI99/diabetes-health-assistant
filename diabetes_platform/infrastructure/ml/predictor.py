"""Load only the project's trusted classifier, with matching features and hash."""
# 模块说明：只加载"可信"的分类模型——加载前校验特征名、方案版本与 SHA256 哈希，三者任一不匹配即拒绝。

import hashlib  # 标准库：计算模型文件的 SHA256 摘要，用于完整性校验
import json  # 标准库：读取模型元数据 metadata.json

import joblib  # 第三方库：加载 joblib 序列化的 sklearn 模型
import pandas as pd  # 第三方库：把特征值组装成模型所需的 DataFrame

from diabetes_platform.core.errors import (
    PredictionUnavailable,  # 项目自定义异常：预测服务不可用
)
from diabetes_platform.domain.health.features import (  # 领域层：字段方案版本、特征名、特征校验
    SCHEMA_VERSION,
    feature_names,
    validate_features,
)


class Predictor:  # 风险评分预测器：负责加载模型并输出风险分数
    def __init__(
        self, directory
    ):  # directory：模型文件所在目录（如 artifacts/predictor）
        self.directory = directory  # 保存模型目录路径
        self.model = None  # 模型对象：加载成功前为 None
        self.version = (
            "unavailable"  # 模型版本标识：默认不可用，加载成功后改为哈希前12位
        )

    def load(self):  # 加载并校验模型文件；任何环节失败都会让服务保持"不可用"状态
        model_file = self.directory / "model.joblib"  # 模型本体文件路径
        metadata_file = (
            self.directory / "metadata.json"
        )  # 模型元数据文件路径（记录特征名/版本/哈希）
        try:
            metadata = json.loads(
                metadata_file.read_text(encoding="utf-8")
            )  # 读取并解析元数据
            # 校验一：模型训练时的特征名顺序必须与当前代码定义完全一致，方案版本也必须相同，
            # 否则字段对不上号，预测结果不可信
            if (
                metadata["feature_names"] != feature_names()
                or metadata["schema_version"] != SCHEMA_VERSION
            ):
                raise ValueError("模型字段不匹配")
            digest = hashlib.sha256(
                model_file.read_bytes()
            ).hexdigest()  # 校验二：计算模型文件的 SHA256 摘要
            if (
                digest != metadata["model_sha256"]
            ):  # 与元数据中记录的哈希比对，不一致说明文件被篡改或损坏
                raise ValueError("模型文件校验失败")
            model = joblib.load(model_file)  # 哈希通过后才真正反序列化加载模型
            if list(model.classes_) != [
                0,
                1,
            ]:  # 校验三：二分类模型类别必须恰好是 [0, 1]，顺序固定
                raise ValueError(
                    "模型类别顺序不匹配"
                )  # 否则 predict_proba 的列含义会错位
            self.model = model  # 三道校验全部通过，才把模型挂到实例上
            self.version = digest[
                :12
            ]  # 用哈希前12位作为模型版本号，便于追溯具体是哪个文件
        except Exception as error:  # 上面任何一步失败（文件缺失、JSON 损坏、校验不过、加载异常）统一兜底
            self.model = None  # 确保失败后模型回到不可用状态，不会留下半加载的脏数据
            # 转成项目统一的 PredictionUnavailable 异常向上抛，from error 保留原始异常链方便排查
            raise PredictionUnavailable(
                "模型文件不存在或不兼容，请检查模型准备步骤"
            ) from error

    def predict(self, features):  # 对一组问卷特征做风险预测，返回分数及元信息
        values = validate_features(
            features
        )  # 再次校验并规范化输入（即使上层校验过，也在入口设防）
        if self.model is None:  # 模型未成功加载时拒绝预测
            raise PredictionUnavailable("分类器未就绪，请先准备可信模型文件")
        names = feature_names()  # 取规定顺序的16项特征名
        ordered_values = []  # 按该顺序收集特征值
        for name in names:  # 遍历特征名（顺序必须与训练时一致）
            ordered_values.append(values[name])  # 从校验后的字典取值，保证顺序正确
        frame = pd.DataFrame(
            [ordered_values], columns=names
        )  # 组装成单行 DataFrame，列名即特征名
        score = float(
            self.model.predict_proba(frame)[0, 1]
        )  # 预测属于类别1（糖尿病风险阳性）的概率，取 [0,1] 区间浮点数
        return {  # 组装返回结果
            "score": score,  # 风险分数（0~1，越高风险越大）
            "features": values,  # 校验后的特征值（回显给用户核对）
            "model_version": self.version,  # 模型版本（哈希前12位），便于结果可追溯
            "schema_version": SCHEMA_VERSION,  # 字段方案版本，标识用的是哪套特征定义
            "notice": "研究模型分数，未经临床概率校准，不能据此确诊或排除糖尿病。",  # 免责声明：分数仅供研究参考，不是临床诊断依据
        }

    def explain_change(self, before, after, permutations=64):
        """Seeded permutation Shapley on input changes; model attribution, not causality."""
        import numpy as np

        from diabetes_platform.domain.personal.analysis_planning import METRIC_LABELS

        if self.model is None:
            raise PredictionUnavailable("当前模型未就绪，不能计算贡献")
        if any(
            row["schema_version"] != SCHEMA_VERSION
            or row["model_version"] != self.version
            for row in (before, after)
        ):
            raise PredictionUnavailable(
                "两次记录必须与当前已加载的模型和问卷版本一致，历史模型未加载时不重算"
            )
        a, b = (
            validate_features(before["features"]),
            validate_features(after["features"]),
        )
        names = feature_names()
        changed = [name for name in names if a[name] != b[name]]
        # Fixed seed and a strict work budget make results reproducible and bounded.
        rng = np.random.default_rng(42)
        orders = (
            [list(rng.permutation(changed)) for _ in range(permutations)]
            if changed
            else []
        )
        samples, paths = [a, b], []
        for order in orders:
            current = a.copy()
            indices = [0]
            for name in order:
                current = {**current, name: b[name]}
                indices.append(len(samples))
                samples.append(current)
            paths.append((order, indices))
        frame = pd.DataFrame(samples, columns=names)
        predictions = np.asarray(self.model.predict_proba(frame))[:, 1]
        if not np.isfinite(predictions).all():
            raise PredictionUnavailable("模型输出异常，贡献未计算")
        if any(
            abs(float(predictions[i]) - row["score"]) > 1e-6
            for i, row in enumerate((before, after))
        ):
            raise PredictionUnavailable(
                "当前重算结果与保存分数不一致，已停止贡献分析以避免错误归因"
            )
        contributions = dict.fromkeys(changed, 0.0)
        for order, indices in paths:
            for position, name in enumerate(order):
                contributions[name] += (
                    float(
                        predictions[indices[position + 1]]
                        - predictions[indices[position]]
                    )
                    / permutations
                )
        delta = float(predictions[1] - predictions[0])
        total = sum(contributions.values())
        return {
            "status": "available",
            "method": "permutation_shapley_input_change",
            "permutations": len(orders),
            "seed": 42,
            "model_version": self.version,
            "score_delta": delta,
            "contribution_sum": total,
            "residual": delta - total,
            "evaluated_samples": len(samples),
            "items": [
                {
                    "field": name,
                    "label": METRIC_LABELS[name],
                    "before": a[name],
                    "after": b[name],
                    "contribution": value,
                }
                for name, value in sorted(
                    contributions.items(), key=lambda item: abs(item[1]), reverse=True
                )
            ],
            "notice": "以两次实际输入为端点，对变更特征的替换顺序做固定种子的64次采样；近似Shapley贡献依赖模型和基准，假设混合输入不一定真实存在。不是医学因果、干预效果或健康建议。",
        }
