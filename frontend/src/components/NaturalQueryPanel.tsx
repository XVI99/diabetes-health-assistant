import { useEffect, useRef, useState } from 'react'
import { request } from '../api'

type Draft = {
  question: string
  metric: string
  start: string
  end: string
  group_by: string
  channel: string | null
  age_band: string | null
}
type Plan = {
  status: string
  plan: Draft | null
  questions: string[]
  reference_date: string
  origin: string
  notice: string
}
type Progress = { node: string; state: string; elapsed_ms?: number }
type QueryResult = {
  rows: { label?: string; value: number | null }[]
  sql: string
  notice: string
  source: { provenance: string; source: string }
}
type Run = {
  id: string
  state: string
  message: string
  events: Progress[]
  result: QueryResult | null
}

const labels: Record<string, string> = {
  screenings: '筛查人次',
  marked: '待复核标记人次',
  followups: '随访记录人次',
  mark_rate: '待复核标记比例',
  followup_rate: '随访记录比例',
  none: '不分组',
  day: '日期',
  channel: '渠道',
  age_band: '年龄组',
  load_context: '核对数据与统计口径',
  extract_keywords: '理解检索词',
  recall_columns: '查找相关字段',
  recall_metrics: '查找指标定义',
  recall_values: '核对渠道和年龄组',
  merge_retrieved_info: '补齐指标依赖与关联键',
  filter_table: '筛选相关表',
  filter_metric: '筛选相关指标',
  schema_pruning: '整理查询上下文',
  generate_sql: '生成查询',
  validate_sql: '校验查询',
  correct_sql: '修正查询',
  readonly_execution: '读取汇总结果',
}

export default function NaturalQueryPanel() {
  const [question, setQuestion] = useState('2026年10月1日至7日社区的随访比例，按年龄组统计')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [run, setRun] = useState<Run | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const stream = useRef<EventSource | null>(null)
  useEffect(() => () => stream.current?.close(), [])

  async function understand() {
    setBusy(true)
    setError('')
    setPlan(null)
    setRun(null)
    try {
      setPlan(await request<Plan>('/api/analytics/natural/plan', { question }))
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '问题理解失败')
    } finally {
      setBusy(false)
    }
  }
  async function execute() {
    if (!plan?.plan) return
    setBusy(true)
    setError('')
    try {
      const created = await request<Run>('/api/agent/runs', { kind: 'query', request: plan.plan })
      setRun(created)
      stream.current?.close()
      const source = new EventSource(`/api/agent/runs/${created.id}/events`)
      stream.current = source
      source.addEventListener('state', (event: MessageEvent<string>) => {
        const next = JSON.parse(event.data) as Run
        setRun(next)
        if (['completed', 'failed', 'cancelled', 'interrupted'].includes(next.state)) {
          source.close()
          setBusy(false)
          if (next.state !== 'completed') setError(next.message)
        }
      })
      source.addEventListener('pause', () => {
        source.close()
        setBusy(false)
        setError('本次观察已结束，可在任务面板查询记录。')
      })
      source.onerror = () => {
        source.close()
        setBusy(false)
        setError('进度连接中断，任务未被重新提交，可在任务面板查询状态。')
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '查询失败')
      setBusy(false)
    }
  }
  const latest = new Map<string, Progress>()
  for (const event of run?.events ?? []) latest.set(event.node, event)
  return (
    <section className="panel">
      <h3>自然语言查询</h3>
      <p className="muted">描述想查的数据，核对条件后执行。</p>
      <form
        onSubmit={(event) => {
          event.preventDefault()
          void understand()
        }}
      >
        <label>
          你的问题
          <textarea
            value={question}
            maxLength={500}
            required
            disabled={busy}
            onChange={(event) => {
              setQuestion(event.target.value)
              setPlan(null)
              setRun(null)
            }}
          />
        </label>
        <button disabled={busy}>{busy ? '正在处理…' : '理解问题并核对条件'}</button>
      </form>
      {error && <p role="alert">{error}</p>}
      {plan && (
        <>
          <p>
            日期参照：{plan.reference_date}。{plan.notice}
          </p>
          {plan.questions.length > 0 && (
            <ul>
              {plan.questions.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          )}
          {plan.plan && (
            <>
              <table>
                <thead>
                  <tr>
                    <th>查询项目</th>
                    <th>核对内容</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>指标</td>
                    <td>{labels[plan.plan.metric] ?? plan.plan.metric}</td>
                  </tr>
                  <tr>
                    <td>筛查队列日期</td>
                    <td>
                      {plan.plan.start} 至 {plan.plan.end}
                    </td>
                  </tr>
                  <tr>
                    <td>分组</td>
                    <td>{labels[plan.plan.group_by] ?? plan.plan.group_by}</td>
                  </tr>
                  <tr>
                    <td>筛选</td>
                    <td>
                      渠道：{plan.plan.channel ?? '全部'}；年龄组：{plan.plan.age_band ?? '全部'}
                    </td>
                  </tr>
                </tbody>
              </table>
              <button disabled={busy} onClick={() => void execute()}>
                确认条件并查询
              </button>
            </>
          )}
        </>
      )}
      {run && (
        <div aria-live="polite">
          <p>任务状态：{run.message}</p>
          <ol>
            {[...latest.values()].map((item) => (
              <li key={item.node}>
                {labels[item.node] ?? item.node}：
                {item.state === 'completed' ? '完成' : item.state === 'running' ? '执行中' : '失败'}
              </li>
            ))}
          </ol>
          {run.result && (
            <>
              <p>{run.result.source.provenance}</p>
              <table>
                <thead>
                  <tr>
                    <th>分组</th>
                    <th>结果</th>
                  </tr>
                </thead>
                <tbody>
                  {run.result.rows.map((row, index) => (
                    <tr key={row.label ?? index}>
                      <td>{row.label ?? '全部'}</td>
                      <td>
                        {row.value === null
                          ? '无可计算数据'
                          : plan?.plan?.metric.endsWith('_rate')
                            ? `${(row.value * 100).toFixed(2)}%`
                            : row.value}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <details>
                <summary>查看查询语句</summary>
                <pre>{run.result.sql}</pre>
              </details>
            </>
          )}
        </div>
      )}
    </section>
  )
}
