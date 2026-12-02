# 公开实验与验证材料

这里公开源码项目的必要验收材料，保留原始字节与SHA-256清单，不上传模型权重、个人数据库、密钥和原件下载缓存。

2026-12-02上传前重新验证：[本轮结果](validation-20261202.json)。后端单次全量616项通过；前端36项测试、lint及生产构建通过。新克隆缺少可选的本地参考tokenizer时，其资产专属测试可能跳过；具体范围与原日志摘要见结果文件。

## 五项深化实验（2026-11-28）

| 主题 | 材料 | 可以据此核对什么 |
| --- | --- | --- |
| 真实检索与消融 | [运行报告](five-deepening-20261128/retrieval-live/report.json)、[分析报告](five-deepening-20261128/retrieval-analysis/report.json)、[逐题丢失位置](five-deepening-20261128/retrieval-analysis/rank-losses.json) | 固定112个切片、20道作者来源题及英文对照，比较BM25、BGE-M3、RRF、精排、动态选择；开发集校准与保留集分开 |
| 上下文工程 | [工程输入对照](five-deepening-20261128/engineering-constraints-final/context.json)、[模型输出对照](five-deepening-20261128/context-live-auditable/report.json)、[原始返回](five-deepening-20261128/context-live-auditable/answers.jsonl) | 合成长父正文中的命中内容是否保留，参考模板Token与供应商usage分别统计 |
| 统一工具执行 | [故障报告](five-deepening-20261128/tool-faults-final/report.json) | 真实执行器配合成读取处理器的12类故障、重复调用与预算检查 |
| 路由与改写 | [逐题路由](five-deepening-20261128/engineering-constraints-final/routing.json)、[逐题保真](five-deepening-20261128/engineering-constraints-final/rewrite.json) | 知识/个人/组合/澄清路由；时间、指标、数值、单位及否定条件 |
| 记忆选择 | [三种输入方案](five-deepening-20261128/engineering-constraints-final/memory.json)、[真实模型对照](five-deepening-20261128/memory-live/report.json) | 无记忆、全部偏好和选择性偏好的输入干扰、Token与遗漏取舍 |
| 源码与测试审计 | [最终审计](five-deepening-20261128/final-audit.json)、[改造差异](five-deepening-20261128/changes.diff) | 首轮失败、后续修复和复测分别保留；616个用例为合并覆盖，不是单次全绿的616项运行 |

这些是小样本、作者标注、公开来源或合成工程输入。检索以来源文档计分，合成提取题不代表健康问答医学准确率；引用ID合法也不等于语义支持。动态截断和偏好数量上限的退步保留在报告中。

报告内部原运行路径、文件摘要与模型别名保持原样；某些诊断日志、临时目录和完整历史源码快照仅在原工作站存在。公开文件及其原始来源映射见 [manifest.json](manifest.json)，不把缺少的本机资产冒充已一并上传。

## 复算示例

准备真实本地BGE-M3与重排权重后，可使用 冻结的来源输入（本机资料：`reports/retrieval-source-20261115`） 重跑五路检索，输出使用新目录：

~~~powershell
uv run --frozen --extra embedding --extra retrieval python -m scripts.experiment_retrieval_language --source-run reports/retrieval-source-20261115 --output artifacts/new-retrieval-run
uv run --frozen python -m scripts.analyze_retrieval_depth --run artifacts/new-retrieval-run --output artifacts/new-retrieval-analysis
uv run --frozen python -m scripts.experiment_five_depth --output artifacts/new-engineering-run
uv run --frozen python -m scripts.experiment_tool_runtime --output artifacts/new-tool-run
~~~

本地模型实验与云端生成分开。云端实验需要自己的服务配置、明确的 `--allow-live` 和调用次数上限；默认回归不消耗真实模型额度。参考分词器计数只有在模板匹配时才能对应服务端输入，不能用Qwen2.5参考计数冒充其他模型精确用量。
