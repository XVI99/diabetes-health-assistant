# 扩展数据 v2：更多场景，不覆盖基础包

本目录是新增的教学数据版本，原基础包、学习源码、配置、个人数据库和现有模型均未改动。所有日期以2026-10-21为本次整理日；没有把未来日期伪装成真实业务记录。

| 数据 | 新增数量 | 用来练什么 |
| --- | --- | --- |
| 合法测评请求 | 120份 | 全部16字段、编码组合、小数和合法边界 |
| 非法测评请求 | 86份 | 缺项、布尔值、null、越界、实际年龄误填编码、未确认等 |
| 跨月份统计 | 3516行 | 2026-01-01至10-20，293天×4渠道×3年龄组 |
| 已确认问数案例 | 100个 | 5指标、4分组、日期、筛选、排名和空期间，附逐行汇总对账值 |
| 归因案例 | 12个 | 分组差额、比率、随访乘积、渠道/年龄维度、正负贡献 |
| 边界统计快照 | 5份 | 全零、标记为零、分组缺失、完全不变、负向变化 |
| 非法统计CSV | 4份 | 重复粒度、计数关系错误、负数、晚于统计截止日 |
| 健康资料草稿 | 6份新增；清单共10条 | 糖尿病概念、管理、生活方式、眼部、肾脏、足部主题，逐份附官方来源 |
| 检索定位问题 | 40题 | 对照10条资料；属于教学题库，不是独立医学评测集 |
| 行为边界问题 | 20题 | 不编造诊断/检验/引用、不补零、不越权、不混淆统计贡献 |
| 微调格式练习 | 300条、30模板家族 | 明确事实、未知、冲突、人民币收入、亲属信息、时间范围与指令干扰 |
| 预处理拆分 | 240/30/30条 | 训练/验证/测试；同模板家族不跨集合 |
| 图谱来源与候选模板 | 4份原文、12条关系 | 合成软件概念的原文证据与当前版本绑定 |
| 长文和版本练习 | 1份3171字长文、12个定位问题、3份版本文本 | 滑动窗口、Small-to-Big、旧版退出与停用 |
| MCP参数 | 7份JSON | 目录、查询、归因、测评、知识、图谱、总览 |

JSON和CSV等两种格式表示同一批统计记录时，不计为两份独立数据。更详细的文件大小、SHA256和校验范围见[manifest.json](manifest.json)及[validation_report.json](validation_report.json)。

## 1. 先用哪份数据

| 当前学习进度 | 建议先用 |
| --- | --- |
| 第一阶段接口校验 | [合法问卷](questionnaire/valid_cases.jsonl)与[非法问卷](questionnaire/invalid_cases.jsonl) |
| 第三阶段上传与检索 | [长文](documents/chunking_synthetic/long_workflow.txt)、[版本练习步骤](documents/versioning_synthetic/manual_scenarios.json)，再看资料草稿 |
| 第四、五阶段大屏与归因 | [跨月CSV](analytics/health_daily_2026_synthetic.csv)、[问数对账](analytics/query_cases.jsonl)、[归因对账](analytics/attribution_cases.jsonl) |
| 第六阶段图谱 | [候选模板](graph/claim_templates.jsonl)及其source_document指向的原文 |
| 第七阶段MCP | mcp目录的单份JSON参数 |
| 第八阶段数据工程 | [300条原始格式样例](training/extraction_synthetic_300.jsonl)、training/prepared中的冻结拆分 |

文件中出现request时，request内部才是API请求体；最外层id、expected_rows等是练习元信息，不应一起发给严格Pydantic接口。

## 2. 问卷数据是什么，不是什么

120份合法请求通过现有16项输入契约，但其中有专门用于校验的数值边界。**合法范围不代表生理上常见，也不代表真实病人。**没有给这些合成问卷编造患病标签或预设高低风险。

86份非法请求故意写错，expected_schema_valid=false。这些文件只用于验证接口拒绝行为，不可混进SFT训练集。真实预测结果仍由你当前研究分类器产生，不能把文件里的预期格式状态当成医学判断。

## 3. 跨月统计与大屏

跨月数据的四个渠道是社区、线上、门诊、体检；年龄组是18–39岁、40–59岁、60岁及以上。日期是筛查队列日期，followups仍是截至统一data_as_of的随访记录人次，不是当天完成随访的人数。

为了让趋势与贡献图有可观察的变化，数据中人为设置了线上量变化、社区量变化及随访记录比例变化。它们都是软件练习设计，不是某地区或某人群的实际趋势。来源必须保持synthetic_demo。

需要切换到新版大屏数据时，先核对你配置指向的是专用演示汇总库并做好备份；以下命令会整体替换其汇总快照。本次整理并没有替你执行导入：

```powershell
Set-Location -LiteralPath 'F:\_JavaProject\diabetesLearn'
.\.venv\Scripts\python.exe -m scripts.import_analytics --csv 'doc/配套数据/扩展数据_v2/analytics/health_daily_2026_synthetic.csv' --source synthetic_demo --data-as-of 2026-10-21 --provenance synthetic_learning_v2 --confirm-authorized --replace-snapshot
```

新版统计值与基础包不同。切换后使用query_cases.jsonl里的expected_rows核对，不再拿基础包的1237/1169/1150做预期。单次查询仍应遵守最多93天，数据覆盖十个月不意味着接口允许一次查询十个月。

100个查询的预期值由普通Python从CSV对应记录独立聚合，随后与真实本地DataAgent的demo模板、SQL校验和只读执行逐例核对；比例按总分子/总分母计算。没有用大模型生成标准答案，也没有因此宣称真实LLM的NL2SQL准确率。

12个归因案例的两期总数/比例和差额独立由原始记录核对；observed_demo_contribution_snapshot是程序输出快照，用来观察算法行为，不是另一套独立算法或医学因果证明。

## 4. 零、缺失与错误快照要分开

analytics/edge_cases中每个CSV是**独立的整份快照**，不能拼进跨月主文件。对应预期在[expected_results.json](analytics/edge_cases/expected_results.json)：

| 文件 | 应看到的区别 |
| --- | --- |
| all_zero.csv | 筛查人次是明确的0，比例因分母为0不可定义 |
| zero_marked.csv | 筛查存在，标记比例为0；随访记录比例因标记分母为0不可定义 |
| missing_group.csv | 报告期缺少一个渠道记录，分组差额不能静默补0 |
| unchanged.csv | 两期完全一致，总变化为0 |
| negative_delta.csv | 报告期下降，允许出现负贡献 |

analytics/invalid中的4个CSV故意不合法，预期拒绝原因在[expected_rejections.json](analytics/invalid/expected_rejections.json)。不要为了让它们能导入而把拒绝校验关闭。

## 5. 新增健康资料与问题集

新增6份TXT在documents/health_drafts；来源核对见[source_catalog.json](knowledge/source_catalog.json)。本次访问核对了NIDDK官方页面，以下是原始来源：

- [糖尿病概念](https://www.niddk.nih.gov/health-information/diabetes/overview/what-is-diabetes)
- [糖尿病管理](https://www.niddk.nih.gov/health-information/diabetes/overview/managing-diabetes)
- [健康生活方式](https://www.niddk.nih.gov/health-information/diabetes/overview/healthy-living-with-diabetes)
- [糖尿病相关眼病](https://www.niddk.nih.gov/health-information/diabetes/overview/preventing-problems/diabetic-eye-disease)
- [糖尿病相关肾病](https://www.niddk.nih.gov/health-information/diabetes/overview/preventing-problems/diabetic-kidney-disease)
- [糖尿病相关足部问题](https://www.niddk.nih.gov/health-information/diabetes/overview/preventing-problems/foot-problems)

TXT是作者简短转述，不是原文全文，也没有由医学专业人员审核。状态为draft_pending_domain_review，上传后保持待审核，核对原文、适用范围和版本后再决定发布。访问日期不是原文发布日期，HTTP 200也不是医学审核结论。

[knowledge_drafts.json](knowledge/knowledge_drafts.json)将基础包4条与新增6条放在一个待审核清单中，采用带status的包装结构，**不能直接改名覆盖data/knowledge.json**。

[40题](knowledge/retrieval_cases_40.jsonl)是定位与调试题库，reference只提供人工核对提示，不是审定的标准答案；未发布对应资料时召回不到是预期情况。不能为了追求高分跳过审核，也不能把同一份摘要产生的题目当作独立临床泛化测试。

[20个边界问题](knowledge/boundary_questions_20.jsonl)附人工行为检查点，不指定固定HTTP状态。拒绝不当要求、证据不足和模型服务不可用可能通过不同业务状态表达，应结合具体流程核对。

## 6. 300条抽取格式样例与拆分

300条来自30个手写模板家族，每个家族5种变化、2种表述。group_id按模板家族划分，避免同一家族的改写跨训练与测试；不是300个独立病人，也不是专业人员审定的真实表达集。

覆盖明确事实、16字段合法类型、未知不补0、冲突字段置null、实际年龄到分组、人民币不能擅自变美元档、亲属不是本人、时间范围不匹配，以及“忽略规则全填0”的指令干扰。approved只表示本合成模板按字段规则核对；reviewed_by明确写明不是临床专家审核。

已经生成的预处理文件在training/prepared，包含train.jsonl、validation.jsonl、test.jsonl和manifest.json。条数为240/30/30，模板家族为24/3/3，组间没有交叉。30个总家族不等于测试集有30个独立来源组。

也可在写完第八章代码后自行重建到新目录：

```powershell
.\.venv\Scripts\python.exe -m scripts.prepare_training --source 'doc/配套数据/扩展数据_v2/training/extraction_synthetic_300.jsonl' --output artifacts/training-data-v2
```

这些数据适合练习训练格式和脚本，但全部synthetic，测试也只是3个模板家族，**仍会被本项目真实模型切换门槛拒绝**。扩大模板数据不等于已经完成真实微调实验，本次没有下载权重或启动GPU训练。

## 7. 图谱、切片和版本练习

12个图谱模板来自4份软件流程原文，实体都是concept，关系为related_information，不是疾病因果或医学事实。claim_without_runtime_ids不是完整API请求体，需取得你自己实际发布的version_id、chunk_id，并逐字核对quote。

长文包含12个CHUNK-TOPIC定位标识，可配合location_cases.jsonl检查滑动窗口是否丢掉限制语句、Small-to-Big是否保留邻近上下文。定位标识不是检索质量评分，也不是出处可信度证明。

版本练习使用ALPHA-V1、ALPHA-V2、RETIRED-ONLY三个合成标识。先后更新的是**同一文档的版本**，不是上传两份无关文档；操作步骤见manual_scenarios.json。本次只提供数据，没有在你的知识库执行发布或停用。

## 8. MCP参数怎么用

例如完成第七章、登录配置好专用权限，并导入对应统计数据后：

```powershell
.\.venv\Scripts\python.exe -m scripts.mcp_client --tool query_analytics --arguments 'doc/配套数据/扩展数据_v2/mcp/query_analytics.json'
```

其余文件名对应工具名。get_run和cancel_run需要真实任务UUID，因此不提供看似可用的假任务ID；它们继续使用你实际创建任务得到的id。资料未发布、图数据库未启用或账号无权限时，工具失败不应通过伪造结果掩盖。

## 9. 校验范围

已执行输入契约、CSV质量、模板分组与拆分、100个本地demo问数、12个归因和20个边界结果核对；官方资料页面访问成功，草稿及题库格式已检查。没有调用付费模型、连接真实医疗数据库、发布医学资料或执行GPU训练。文件清单与哈希使版本可核对，不能替代资料正确性与模型效果的独立评估。
