import { useState } from 'react'
import type * as echarts from 'echarts'
import { request } from '../api'
import type { Scope, Attribution } from '../businessTypes'
import Chart from './Chart'

function previousPeriod(scope: Scope) {
  const start = Date.parse(scope.start + 'T00:00:00Z'),
    end = Date.parse(scope.end + 'T00:00:00Z')
  const length = end - start + 86400000
  return {
    start: new Date(start - length).toISOString().slice(0, 10),
    end: new Date(start - 86400000).toISOString().slice(0, 10),
  }
}
function Waterfall({
  result,
  isRate,
}: {
  result: Extract<Attribution, { status: 'completed' }>
  isRate: boolean
}) {
  const labels = ['基期', ...result.contributions.map((row) => row.label), '报告期']
  let running = result.baseline
  const values: number[][] = [[0, 0, result.baseline, result.baseline]]
  result.contributions.forEach((row, index) => {
    const next = running + row.value
    values.push([index + 1, running, next, row.value])
    running = next
  })
  values.push([labels.length - 1, 0, result.report, result.report])
  const option: echarts.EChartsOption = {
    grid: { left: 70, right: 25, top: 30, bottom: 100 },
    tooltip: {
      renderMode: 'richText',
      formatter: (params) => {
        const item = Array.isArray(params) ? params[0] : params
        const row = item.value as number[]
        const endpoint = row[0] === 0 || row[0] === labels.length - 1
        return `${labels[row[0]]}：${isRate ? (row[3] * 100).toFixed(3) + (endpoint ? '%' : '个百分点') : row[3].toFixed(3) + '人次'}`
      },
    },
    xAxis: {
      type: 'category',
      data: labels,
      axisLabel: { color: '#b9ccdf', interval: 0, rotate: 20 },
    },
    yAxis: {
      type: 'value',
      axisLabel: {
        color: '#b9ccdf',
        formatter: (value) => (isRate ? (value * 100).toFixed(1) + '%' : String(value)),
      },
    },
    series: [
      {
        type: 'custom',
        encode: { x: 0, y: [1, 2] },
        data: values,
        renderItem: (_params, api) => {
          const index = Number(api.value(0))
          const start = api.coord([index, Number(api.value(1))])
          const end = api.coord([index, Number(api.value(2))])
          return {
            type: 'rect',
            shape: {
              x: start[0] - 14,
              y: Math.min(start[1], end[1]),
              width: 28,
              height: Math.abs(start[1] - end[1]),
            },
            style: {
              fill:
                index === 0 || index === labels.length - 1
                  ? '#70aaff'
                  : Number(api.value(3)) >= 0
                    ? '#52d6c6'
                    : '#f4a58b',
            },
          }
        },
      },
    ],
  }
  return <Chart option={option} label="从基期经统计贡献到报告期的瀑布图" />
}
export default function AttributionPanel({
  scope,
  expectedHash,
}: {
  scope: Scope
  expectedHash: string
}) {
  const initial = previousPeriod(scope)
  const [start, setStart] = useState(initial.start)
  const [end, setEnd] = useState(initial.end)
  const [metric, setMetric] = useState('followups')
  const [strategy, setStrategy] = useState('auto')
  const [dimension, setDimension] = useState('channel')
  const [result, setResult] = useState<Attribution | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function analyze() {
    setBusy(true)
    setResult(null)
    setError('')
    try {
      const plan = {
        question: '分析已确认范围的统计变化',
        metric,
        group_by: 'none',
        channel: scope.channel,
        age_band: scope.age_band,
      }
      const value = await request<Attribution>('/api/analytics/attribution', {
        baseline: { ...plan, start, end },
        report: { ...plan, start: scope.start, end: scope.end },
        strategy,
        dimension,
        top_k: 6,
      })
      if (value.source.sha256 !== expectedHash)
        throw new Error('数据快照已更新，请先刷新整屏，避免混用图表与归因来源。')
      setResult(value)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '分析失败')
    } finally {
      setBusy(false)
    }
  }
  const isRate = (result?.scope.baseline.metric ?? metric).endsWith('_rate')
  return (
    <article>
      <h3>指标变化与统计贡献</h3>
      <p>
        报告期沿用已应用的大屏范围：{scope.start}—{scope.end}
        。所有策略都是统计分配，不是医学因果。
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void analyze()
        }}
        className="filters"
      >
        <label>
          基期开始
          <input
            disabled={busy}
            required
            type="date"
            value={start}
            onChange={(e) => setStart(e.target.value)}
          />
        </label>
        <label>
          基期结束
          <input
            disabled={busy}
            required
            type="date"
            value={end}
            onChange={(e) => setEnd(e.target.value)}
          />
        </label>
        <label>
          指标
          <select
            disabled={busy}
            value={metric}
            onChange={(e) => {
              setMetric(e.target.value)
              setResult(null)
            }}
          >
            <option value="screenings">筛查人次</option>
            <option value="marked">待复核标记人次</option>
            <option value="followups">随访记录人次</option>
            <option value="mark_rate">待复核标记比例</option>
            <option value="followup_rate">随访记录比例</option>
          </select>
        </label>
        <label>
          策略
          <select disabled={busy} value={strategy} onChange={(e) => setStrategy(e.target.value)}>
            <option value="auto">按指标选择</option>
            <option value="additive">分组差额</option>
            <option value="ratio">比例与构成分解</option>
            <option value="product">乘积因素Shapley</option>
          </select>
        </label>
        <label>
          分组维度
          <select disabled={busy} value={dimension} onChange={(e) => setDimension(e.target.value)}>
            <option value="channel">渠道</option>
            <option value="age_band">年龄组</option>
          </select>
        </label>
        <button disabled={busy}>{busy ? '分析中…' : '确认范围并分析'}</button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <>
          <p>{result.notice}</p>
          <p>
            已执行基期：{result.scope.baseline.start}—{result.scope.baseline.end}；已执行报告期：
            {result.scope.report.start}—{result.scope.report.end}。
          </p>
          <p>
            使用方法：
            {(
              {
                product: '乘积因素Shapley',
                ratio: '比例与构成分解',
                additive: '分组差额',
              } as Record<string, string>
            )[result.method] ?? result.method}
          </p>
          {result.status === 'not_applicable' ? (
            <p>本次不适用：{result.reason}</p>
          ) : (
            <>
              <p>
                基期：
                {isRate
                  ? (result.baseline * 100).toFixed(3) + '%'
                  : result.baseline.toFixed(3) + '人次'}
                ；报告期：
                {isRate
                  ? (result.report * 100).toFixed(3) + '%'
                  : result.report.toFixed(3) + '人次'}
                ；差额：
                {isRate
                  ? (result.delta * 100).toFixed(3) + '个百分点'
                  : result.delta.toFixed(3) + '人次'}
              </p>
              <Waterfall result={result} isRate={isRate} />
              <p>
                贡献精确对账：
                {result.reconciliation.exact_rational ? '通过' : '未通过'}
                ；合并的小贡献项：{result.pruning.combined_items}；不变因素：
                {result.pruned_factors.join('、') || '无'}。
              </p>
              <details>
                <summary>核对全部贡献与计算记录</summary>
                <table>
                  <thead>
                    <tr>
                      <th>贡献项</th>
                      <th>{isRate ? '变化（百分点）' : '变化（人次）'}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.all_contributions.map((row) => (
                      <tr key={row.label}>
                        <td>{row.label}</td>
                        <td>{(isRate ? row.value * 100 : row.value).toFixed(6)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <pre>{JSON.stringify(result.reconciliation, null, 2)}</pre>
                <pre>{JSON.stringify(result.trace, null, 2)}</pre>
              </details>
            </>
          )}
        </>
      )}
    </article>
  )
}
