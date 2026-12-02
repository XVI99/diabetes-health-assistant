import NaturalQueryPanel from './NaturalQueryPanel'
import { useState } from 'react'
import { request } from '../api'
import Chart from './Chart'
interface Catalog {
  metrics: Record<string, { label: string; unit: string }>
  values: { channel: string[]; age_band: string[] }
  source: {
    source: string
    data_as_of: string
    rows: number
    provenance: string
  }
  metadata: {
    origin: string
    sha256: string
    methods: string[]
    kibana_url: string
  }
}
interface MetadataHit {
  id: string
  title: string
  routes: string[]
  metadata: { kind: string; field?: string; value?: string }
}
interface MetadataResult {
  method: string
  milliseconds: number
  catalog_origin: string
  snapshot: string
  items: MetadataHit[]
  alignment: {
    selected: { channel?: string; age_band?: string }
    ambiguous: { field: string; values: string[] }[]
    notice: string
  }
}
interface MethodReport extends Partial<MetadataResult> {
  method: string
  status: string
  message?: string
}
const methodLabels: Record<string, string> = {
  hybrid: '多路融合',
  sql_exact: 'SQL目录精确匹配',
  bm25: 'BM25词法检索',
  elasticsearch: 'Elasticsearch全文检索',
  bge_m3: 'BGE-M3稠密与稀疏检索',
  tei_base: 'TEI + BGE-base中文模型',
  tei_large: 'TEI + BGE-large中文模型',
  api: '兼容API向量检索',
}
interface Result {
  status: string
  rows: { label?: string; value: number | null }[]
  sql: string
  parameters: Record<string, string>
  schema: unknown
  source: Catalog['source']
  trace: unknown
  notice: string
}
interface Comparison {
  baseline: Result
  report: Result
  differences: {
    label: string
    baseline: number | null
    report: number | null
    delta: number | null
  }[]
  notice: string
}
function ResultChart({ result }: { result: Result }) {
  return result.status === 'completed' ? (
    <Chart
      label="汇总查询图表"
      option={{
        tooltip: { trigger: 'axis' },
        xAxis: {
          type: 'category',
          data: result.rows.map((r) => r.label ?? '全部'),
        },
        yAxis: { type: 'value' },
        series: [{ type: 'bar', data: result.rows.map((r) => r.value) }],
      }}
    />
  ) : (
    <p>该范围没有可用值，未用0代替缺失。</p>
  )
}
export default function AnalyticsPanel() {
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [question, setQuestion] = useState('按渠道统计筛查人次')
  const [metric, setMetric] = useState('screenings')
  const [group, setGroup] = useState('channel')
  const [start, setStart] = useState('2026-10-08')
  const [end, setEnd] = useState('2026-10-14')
  const [baselineStart, setBaselineStart] = useState('2026-10-01')
  const [baselineEnd, setBaselineEnd] = useState('2026-10-07')
  const [channel, setChannel] = useState('')
  const [age, setAge] = useState('')
  const [order, setOrder] = useState('label')
  const [method, setMethod] = useState('hybrid')
  const [alignDimensions, setAlignDimensions] = useState(true)
  const [metadataResult, setMetadataResult] = useState<MetadataResult | null>(null)
  const [methodReports, setMethodReports] = useState<MethodReport[]>([])
  const [result, setResult] = useState<Result | null>(null)
  const [comparison, setComparison] = useState<Comparison | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function run(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '操作失败')
    } finally {
      setBusy(false)
    }
  }
  function plan(from = start, to = end) {
    return {
      question,
      metric,
      group_by: group,
      start: from,
      end: to,
      channel: channel || null,
      age_band: age || null,
      order,
      metadata_method: method,
      align_dimensions: alignDimensions,
    }
  }
  return (
    <section>
      <h2>汇总数据查询</h2>
      <NaturalQueryPanel />
      <p className="muted">查询筛查与随访汇总，不包含个人问卷。</p>
      <button
        disabled={busy}
        onClick={() =>
          void run(async () => {
            setCatalog(await request<Catalog>('/api/analytics/catalog', {}))
          })
        }
      >
        加载数据目录
      </button>
      {catalog && (
        <>
          <p>
            来源：{catalog.source.source}；统计截止：{catalog.source.data_as_of}
            ；汇总行：{catalog.source.rows}
          </p>
          <p>{catalog.source.provenance}</p>
          <p>
            元数据来源：{catalog.metadata.origin}；可分别检查真实字段、指标及维度取值的命中结果。
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault()
              setComparison(null)
              setResult(null)
              void run(async () => {
                setResult(await request<Result>('/api/analytics/query', plan()))
              })
            }}
          >
            <label>
              自然语言问题
              <textarea
                required
                maxLength={500}
                value={question}
                onChange={(e) => {
                  setQuestion(e.target.value)
                  setMetadataResult(null)
                  setMethodReports([])
                }}
              />
            </label>
            <label>
              <input
                type="checkbox"
                checked={alignDimensions}
                onChange={(e) => setAlignDimensions(e.target.checked)}
              />
              自动采用问题中无歧义的目录取值或已审核别名
            </label>
            <details>
              <summary>元数据检索与方法对照</summary>
              <p>
                例如“社区卫生服务筛查”可核对到实际渠道“社区”。语义相近的候选需要你确认后再用作筛选。
              </p>
              <label>
                检索方法
                <select
                  value={method}
                  onChange={(e) => {
                    setMethod(e.target.value)
                    setMetadataResult(null)
                  }}
                >
                  {catalog.metadata.methods.map((name) => (
                    <option key={name} value={name}>
                      {methodLabels[name] ?? name}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    setMetadataResult(
                      await request<MetadataResult>('/api/analytics/metadata/search', {
                        question,
                        method,
                      }),
                    )
                  })
                }
              >
                预览元数据与取值
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const data = await request<{ methods: MethodReport[] }>(
                      '/api/analytics/metadata/compare',
                      { question },
                    )
                    setMethodReports(data.methods)
                  })
                }
              >
                对照全部已配置方法
              </button>
              {catalog.metadata.kibana_url && (
                <p>
                  <a
                    href={`${catalog.metadata.kibana_url}/app/dev_tools#/console`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    打开Kibana检索调试
                  </a>
                </p>
              )}
              {metadataResult && (
                <article>
                  <p>
                    {methodLabels[metadataResult.method]}；目录来自{metadataResult.catalog_origin}
                    ；本次耗时{metadataResult.milliseconds}毫秒。
                  </p>
                  <p>{metadataResult.alignment.notice}</p>
                  {metadataResult.alignment.ambiguous.map((item) => (
                    <p className="error" key={item.field}>
                      取值有歧义：{item.values.join('、')}，请手动选择。
                    </p>
                  ))}
                  {Object.keys(metadataResult.alignment.selected).length > 0 && (
                    <>
                      <p>唯一匹配：{Object.values(metadataResult.alignment.selected).join('、')}</p>
                      <button
                        type="button"
                        onClick={() => {
                          if (metadataResult.alignment.selected.channel)
                            setChannel(metadataResult.alignment.selected.channel)
                          if (metadataResult.alignment.selected.age_band)
                            setAge(metadataResult.alignment.selected.age_band)
                        }}
                      >
                        采用唯一匹配的筛选值
                      </button>
                    </>
                  )}
                  <table>
                    <thead>
                      <tr>
                        <th>命中元数据</th>
                        <th>实际取值</th>
                        <th>命中方法</th>
                        <th>确认筛选</th>
                      </tr>
                    </thead>
                    <tbody>
                      {metadataResult.items.slice(0, 10).map((item) => (
                        <tr key={item.id}>
                          <td>{item.title}</td>
                          <td>{item.metadata.value ?? '—'}</td>
                          <td>
                            {item.routes.map((name) => methodLabels[name] ?? name).join('、')}
                          </td>
                          <td>
                            {item.metadata.kind === 'dimension_value' && (
                              <button
                                type="button"
                                onClick={() => {
                                  if (item.metadata.field === 'channel' && item.metadata.value)
                                    setChannel(item.metadata.value)
                                  if (item.metadata.field === 'age_band' && item.metadata.value)
                                    setAge(item.metadata.value)
                                }}
                              >
                                采用“{item.metadata.value}”
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </article>
              )}
              {methodReports.length > 0 && (
                <article>
                  <p>
                    同一问题的实际命中与耗时；首次加载、机器资源会影响耗时，不同方法的原始分数不能直接比较。
                  </p>
                  <table>
                    <thead>
                      <tr>
                        <th>方法</th>
                        <th>执行状态</th>
                        <th>耗时（毫秒）</th>
                        <th>前3项命中</th>
                      </tr>
                    </thead>
                    <tbody>
                      {methodReports.map((item) => (
                        <tr key={item.method}>
                          <td>{methodLabels[item.method] ?? item.method}</td>
                          <td>
                            {item.status === 'completed' ? '已执行' : (item.message ?? '不可用')}
                          </td>
                          <td>{item.milliseconds ?? '—'}</td>
                          <td>
                            {item.items
                              ?.slice(0, 3)
                              .map((hit) => hit.title)
                              .join('；') ?? '未返回'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </article>
              )}
            </details>
            <label>
              已确认指标
              <select value={metric} onChange={(e) => setMetric(e.target.value)}>
                {Object.entries(catalog.metrics).map(([key, item]) => (
                  <option value={key} key={key}>
                    {item.label}（{item.unit}）
                  </option>
                ))}
              </select>
            </label>
            <label>
              分组
              <select value={group} onChange={(e) => setGroup(e.target.value)}>
                <option value="none">不分组</option>
                <option value="day">每日趋势</option>
                <option value="channel">渠道</option>
                <option value="age_band">年龄组</option>
              </select>
            </label>
            <label>
              开始日期
              <input
                type="date"
                required
                value={start}
                onChange={(e) => setStart(e.target.value)}
              />
            </label>
            <label>
              结束日期
              <input type="date" required value={end} onChange={(e) => setEnd(e.target.value)} />
            </label>
            <label>
              渠道筛选
              <select value={channel} onChange={(e) => setChannel(e.target.value)}>
                <option value="">
                  {alignDimensions ? '未手选：识别问题中的唯一取值' : '全部'}
                </option>
                {catalog.values.channel.map((v) => (
                  <option key={v}>{v}</option>
                ))}
              </select>
            </label>
            <label>
              年龄组筛选
              <select value={age} onChange={(e) => setAge(e.target.value)}>
                <option value="">
                  {alignDimensions ? '未手选：识别问题中的唯一取值' : '全部'}
                </option>
                {catalog.values.age_band.map((v) => (
                  <option key={v}>{v}</option>
                ))}
              </select>
            </label>
            <label>
              排序
              <select value={order} onChange={(e) => setOrder(e.target.value)}>
                <option value="label">按分组标签</option>
                <option value="value_desc">按指标从高到低排名</option>
              </select>
            </label>
            <button disabled={busy}>确认口径并查询</button>
          </form>
          <details>
            <summary>与基期比较（主表单为报告期）</summary>
            <label>
              基期开始
              <input
                type="date"
                value={baselineStart}
                onChange={(e) => setBaselineStart(e.target.value)}
              />
            </label>
            <label>
              基期结束
              <input
                type="date"
                value={baselineEnd}
                onChange={(e) => setBaselineEnd(e.target.value)}
              />
            </label>
            <button
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  setResult(null)
                  setComparison(null)
                  setComparison(
                    await request<Comparison>('/api/analytics/compare', {
                      baseline: plan(baselineStart, baselineEnd),
                      report: plan(),
                    }),
                  )
                })
              }
            >
              确认两期范围并比较
            </button>
          </details>
        </>
      )}
      {result && (
        <article>
          <p>{result.notice}</p>
          <p>
            状态：{result.status}；来源：{result.source.source}
          </p>
          <ResultChart result={result} />
          <table>
            <thead>
              <tr>
                <th>分组</th>
                <th>指标值</th>
              </tr>
            </thead>
            <tbody>
              {result.rows.map((r, i) => (
                <tr key={i}>
                  <td>{r.label ?? '全部'}</td>
                  <td>{r.value ?? '无值/分母为0'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <details>
            <summary>核对查询与执行步骤</summary>
            <pre>{result.sql}</pre>
            <pre>{JSON.stringify(result.parameters, null, 2)}</pre>
            <pre>{JSON.stringify(result.schema, null, 2)}</pre>
            <pre>{JSON.stringify(result.trace, null, 2)}</pre>
          </details>
        </article>
      )}
      {comparison && (
        <article>
          <p>{comparison.notice}</p>
          <table>
            <thead>
              <tr>
                <th>分组</th>
                <th>基期</th>
                <th>报告期</th>
                <th>差额</th>
              </tr>
            </thead>
            <tbody>
              {comparison.differences.map((r) => (
                <tr key={r.label}>
                  <td>{r.label}</td>
                  <td>{r.baseline ?? '缺失'}</td>
                  <td>{r.report ?? '缺失'}</td>
                  <td>{r.delta ?? '不可直接比较'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </article>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  )
}
