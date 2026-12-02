# 配套数据与使用说明

此前部分样例只写在教程里，没有单独整理成文件。本包补齐这些文件，并附上当前分类器使用的原始调查数据、可信模型副本和字段代码手册。

基础包共14个数据或模型文件，约29.7 MB，另有本说明和[SHA256清单](manifest.json)。本次只在doc/配套数据下新增文件，没有替换你的手写源码、现有数据、模型、配置或数据库。

需要更多场景时使用[扩展数据 v2](扩展数据_v2/README.md)：新增120份合法与86份非法问卷、3516行跨月统计、100个问数与12个归因案例、300条抽取格式练习、健康资料草稿、检索问题和图谱等文件。基础包与扩展包各有独立清单，不混用两版的统计对账值。

## 1. 文件清单

| 文件 | 数量 | 对应阶段与用途 | 性质 |
| --- | --- | --- | --- |
| [data/knowledge.json](data/knowledge.json) | 4条 | 第一、三阶段初始知识 | 作者短说明，不是完整医学知识库 |
| [data/demo_daily.json](data/demo_daily.json) | 126行 | 第一阶段演示大屏 | 固定合成数据 |
| [examples/assessment.json](examples/assessment.json) | 16项问卷 | 第一阶段测评请求与后续回归 | 合成请求，BMI保留小数 |
| [examples/retrieval_cases.jsonl](examples/retrieval_cases.jsonl) | 4题 | 第三阶段检索评测格式 | 小样例，不是独立医学评测集 |
| [examples/analytics_synthetic.csv](examples/analytics_synthetic.csv) | 126行、6列 | 第四、五阶段问数、归因、大屏 | 与演示JSON逐行一致的合成汇总 |
| [examples/mcp_query.json](examples/mcp_query.json) | 1份 | 第七阶段MCP工具参数 | 需要自己的账号权限和实际服务 |
| [training/examples/reviewed.jsonl](training/examples/reviewed.jsonl) | 9条 | 第八阶段清洗、分组与训练格式 | 合成练习，不能证明微调效果 |
| artifacts/predictor/model.joblib（本机资料：`doc/配套数据/artifacts/predictor/model.joblib`） | 1份 | 第一阶段本地推理 | 已有可信研究产物，本次未重新训练 |
| artifacts/predictor/metadata.json（本机资料：`doc/配套数据/artifacts/predictor/metadata.json`） | 1份 | 特征顺序与训练数据哈希 | 当前模型的已有记录 |
| artifacts/predictor/manifest.json（本机资料：`doc/配套数据/artifacts/predictor/manifest.json`） | 1份 | 模型文件与原评估记录 | 不是本次新跑的评估 |
| [data/raw/brfss/diabetes_binary_health_indicators_BRFSS2015.csv](data/raw/brfss/diabetes_binary_health_indicators_BRFSS2015.csv) | 253680行、22列 | 当前分类器原始数据参考 | BRFSS衍生调查；不是随访日报或SFT对话 |
| documents/brfss2015-codebook.pdf（本机资料：`doc/配套数据/documents/brfss2015-codebook.pdf`） | 137页 | 字段口径和第三阶段PDF练习 | CDC代码手册，不是诊疗指南或扫描件 |
| [documents/导入练习-问卷说明.txt](documents/导入练习-问卷说明.txt) | 1份 | 第三阶段上传、切片、审核、引用 | 整理已有4条说明，保留原始参考URL |
| [documents/图谱练习-合成概念.txt](documents/图谱练习-合成概念.txt) | 1份 | 第六阶段候选、审核和证据展示 | 完全合成的学习概念，不是医学关系 |

原始调查CSV来自原项目已有文件，其SHA256与当前模型metadata中的dataset_sha256一致。本包不把文件名当作完整来源证明；二次整理渠道与使用许可仍需在实际研究或再分发时核对。没有把另一份520行、字段不同的diabetes.csv冒充当前模型的训练数据。

## 2. 哪些能互换，哪些不能

原始调查CSV一行是一份调查样本，用于分类器训练与评估；统计CSV一行是日期×渠道×年龄组汇总，用于问数、大屏和贡献分析；SFT JSONL一行是输入描述与目标结构，用于大语言模型字段抽取。这三者不能换个文件名就互相替代。

尤其不能把缺少真实日期、渠道与随访记录的原始调查表，当作实际筛查随访日报；也不能给每行套一句模板，就称为审定的医学问答训练集。

## 3. 怎么放进手写工程

本包中的data、examples、training、artifacts表示目标相对路径，目标根目录为F:\_JavaProject\diabetesLearn。例如本包examples/assessment.json应放到学习工程examples/assessment.json。

你已有模型三件套和demo_daily.json。现有knowledge.json与教程版本字节不同，因此本次只提供副本，不覆盖你的文件。

下面命令只补5份缺失样例，已存在的保留；不更改Python、前端源码、模型和数据库：

```powershell
$learnRoot = 'F:\_JavaProject\diabetesLearn'
$companionRoot = Join-Path $learnRoot 'doc/配套数据'
$sampleFiles = @(
  'examples/assessment.json',
  'examples/retrieval_cases.jsonl',
  'examples/analytics_synthetic.csv',
  'examples/mcp_query.json',
  'training/examples/reviewed.jsonl'
)
foreach ($relative in $sampleFiles) {
  $source = Join-Path $companionRoot $relative
  $target = Join-Path $learnRoot $relative
  if (Test-Path -LiteralPath $target) {
    Write-Host "保留已有文件：$relative"
  } else {
    New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
    Copy-Item -LiteralPath $source -Destination $target
    Write-Host "已补入：$relative"
  }
}
```

复制数据不等于已完成对应阶段代码。不要为了执行第八章命令，跳过前面章节后直接复制整套业务源码。

## 4. 按阶段怎么用

### 第一阶段

补好assessment.json后按第一章做本地推理与接口测试。已有模型和日报不必替换。原始CSV供后续研究或复现分类器训练；第一章加载已有产物，不会自动训练。分类器的训练、划分和评估流程与第八章大语言模型SFT是两件事，本包没有宣称补了CSV就补完了分类器训练教程。

### 第三阶段

先上传documents/导入练习-问卷说明.txt，完成待审核、发布、检索和引用。需要PDF时使用代码手册，来源填写[CDC BRFSS 2015 Codebook](https://www.cdc.gov/brfss/annual_data/2015/pdf/codebook15_llcp.pdf)。它是英文调查字段资料，不覆盖全部糖尿病知识，有可提取文本，不是OCR扫描测试样本。

完成第三章代码并补入样例后：

```powershell
Set-Location -LiteralPath 'F:\_JavaProject\diabetesLearn'
.\.venv\Scripts\python.exe -m scripts.evaluate_retrieval --cases examples/retrieval_cases.jsonl
```

这4题验证小样例链路，不是独立医学质量结论。

### 第四、五阶段

核对目标与备份后，按第四章导入合成CSV：

```powershell
.\.venv\Scripts\python.exe -m scripts.import_analytics --csv examples/analytics_synthetic.csv --source synthetic_demo --data-as-of 2026-10-21 --provenance synthetic_learning_example --confirm-authorized --replace-snapshot
```

该命令会替换配置指向的专用汇总快照，不能对真实业务库随意执行。本次整理数据没有执行它。

样例为2026-10-01至10-14，3个渠道、3个年龄组，共126行。六列为day、channel、age_band、screenings、marked、followups。查询10月1日至7日筛查人次，社区1237、线上1169、门诊1150，用于对账，不代表真实机构。

### 第六阶段

上传图谱练习TXT并完成发布，从实际返回中取得version_id与chunk_id。两个实体类型使用concept，关系related_information，quote逐字引用：

> 学习概念甲与学习概念乙在本次软件练习中存在信息关联。

没有预填UUID，因为它必须属于你当前数据库的实际版本。这个练习只能验证软件流程，不能代替医学关系证据。

### 第七阶段

完成Web、MCP客户端和分析权限后使用mcp_query.json。工具参数不是运行结果；get_run使用你自己收到的任务ID。本包没有账号密码或API-Key。

### 第八阶段

```powershell
.\.venv\Scripts\python.exe -m scripts.prepare_training --source training/examples/reviewed.jsonl --output artifacts/training-data-v1
```

合成练习应拆成训练7条、验证1条、测试1条。发布门槛应拒绝用这些样例证明模型效果。已有输出目录时换新版本目录，不覆盖冻结数据。

## 5. 仍然缺哪些真实资料

| 仍需建设 | 当前样例为什么不足 | 后续工作 |
| --- | --- | --- |
| 系统的糖尿病知识资料 | 4条摘要与调查手册覆盖不足 | 选取有使用权限的指南、健康教育材料，记录主题、版本和适用范围，审核发布 |
| 独立RAG与建议评测集 | 当前问题来自同一小知识集 | 独立出题，审定证据，覆盖无答案、引用错误和不适用问题 |
| 真实筛查随访汇总 | 合成CSV只能验证程序 | 授权接入、脱敏汇总、确认指标和来源批次并对账 |
| 真正用于SFT的审定样例 | 9条不能代表真实表达分布 | 授权来源、脱敏、人工标签、分组防泄漏与冻结测试集 |
| 医学图谱证据集 | 学习概念不是医学事实 | 从可靠资料提候选，核对原文、来源版本与关系范围 |
| OCR与多模态素材 | TXT和文本PDF不能验证扫描识别 | 有授权的扫描PDF、图片、表格及人工核对结果 |
| 本地LLM权重 | 云API-Key不是可下载模型 | 选择有权使用的模型，固定revision、许可与文件哈希 |

这些不足与“教程提到的样例没有单独建文件”不同：真实资料需要采集与审核，不能靠编造更多医学问答补齐。

## 6. 本次数据校验

- 16项测评请求通过教程Pydantic契约。
- 126行CSV通过列、日期、整数、唯一粒度与人次关系校验，和演示JSON逐行一致。
- 4条检索期望URL存在于内置来源中。
- 9条微调格式样例通过标签、分组与7/1/1拆分校验；未训练模型。
- 原始CSV哈希匹配当前模型训练数据记录，模型文件哈希匹配metadata。
- PDF可被读取，共137页；这不证明OCR已联调。
- 每份载荷记录大小和SHA256，没有打包.env、账号库或个人记录。

本轮提供和核对数据，不自动训练、发布、导入数据库或修改手写业务逻辑。
