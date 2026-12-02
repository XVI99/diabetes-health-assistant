import { useEffect, useRef, useState } from 'react'
import { request } from '../api'
import type { Overview, Scope } from '../businessTypes'
import Chart from './Chart'
import AttributionPanel from './AttributionPanel'

const metrics = [
  ['screenings', '筛查人次'],
  ['marked', '待复核标记人次'],
  ['followups', '随访记录人次'],
] as const
const palette = ['#328a70', '#b8aa80', '#799da6']
const axis = { axisLabel: { color: '#647870' } }
function dateLabels(scope: Scope) {
  const result: string[] = []
  for (
    let t = Date.parse(scope.start + 'T00:00:00Z');
    t <= Date.parse(scope.end + 'T00:00:00Z');
    t += 86400000
  )
    result.push(new Date(t).toISOString().slice(0, 10))
  return result
}
export default function BusinessDashboardPanel() {
  const root = useRef<HTMLElement>(null)
  const [start, setStart] = useState('2026-10-08'),
    [end, setEnd] = useState('2026-10-14')
  const [channel, setChannel] = useState(''),
    [age, setAge] = useState('')
  const [values, setValues] = useState<{
    channel: string[]
    age_band: string[]
  }>({ channel: [], age_band: [] })
  const [data, setData] = useState<Overview | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  useEffect(() => {
    let disposed = false
    request<{ values: typeof values }>('/api/analytics/catalog', {})
      .then((value) => {
        if (!disposed) setValues(value.values)
      })
      .catch((cause) => {
        if (!disposed) setError(cause instanceof Error ? cause.message : '目录读取失败')
      })
    return () => {
      disposed = true
    }
  }, [])
  async function load() {
    setBusy(true)
    setError('')
    setData(null)
    try {
      setData(
        await request<Overview>('/api/analytics/overview', {
          start,
          end,
          channel: channel || null,
          age_band: age || null,
        }),
      )
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '总览读取失败')
    } finally {
      setBusy(false)
    }
  }
  async function fullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await root.current?.requestFullscreen()
    } catch {
      setError('浏览器没有允许全屏，可使用浏览器自己的全屏功能。')
    }
  }
  const applied: Scope | null = data ? { ...data.period, ...data.filters } : null
  const dates = applied ? dateLabels(applied) : []
  const byDay = new Map(data?.daily.map((row) => [row.label, row]))
  return (
    <section className="dashboard" ref={root}>
      <div className="dashboard-title">
        <h2>筛查与随访</h2>
        <button onClick={() => void fullscreen()}>切换全屏</button>
      </div>

      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault()
          void load()
        }}
      >
        <label>
          开始日期
          <input
            disabled={busy}
            type="date"
            required
            value={start}
            onChange={(e) => setStart(e.target.value)}
          />
        </label>
        <label>
          结束日期
          <input
            disabled={busy}
            type="date"
            required
            min={start}
            value={end}
            onChange={(e) => setEnd(e.target.value)}
          />
        </label>
        <label>
          渠道
          <select disabled={busy} value={channel} onChange={(e) => setChannel(e.target.value)}>
            <option value="">全部</option>
            {values.channel.map((value) => (
              <option key={value}>{value}</option>
            ))}
          </select>
        </label>
        <label>
          年龄组
          <select disabled={busy} value={age} onChange={(e) => setAge(e.target.value)}>
            <option value="">全部</option>
            {values.age_band.map((value) => (
              <option key={value}>{value}</option>
            ))}
          </select>
        </label>
        <button disabled={busy}>{busy ? '刷新中…' : '应用筛选'}</button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {data && applied && (
        <>
          <p>
            数据来源：
            {data.source === 'synthetic_demo'
              ? '合成演示快照（不是实际筛查记录）'
              : '审核汇总导入（依据导入记录核对）'}
            ；统计截止：{data.source_details.data_as_of}；本次读取：
            {new Date(data.generated_at).toLocaleString()}。
          </p>
          <p>
            已应用：{applied.start}—{applied.end}；渠道：
            {applied.channel ?? '全部'}；年龄组：{applied.age_band ?? '全部'}
            。该筛选的已导入数据覆盖：{data.available_period.start ?? '未知'}—
            {data.available_period.end ?? '未知'}。
          </p>
          <div className="kpis">
            {metrics.map(([key, label]) => (
              <div key={key}>
                {label}
                <strong>{data.totals[key]?.toLocaleString() ?? '无数据'}</strong>
              </div>
            ))}
            <div>
              随访记录比例
              <strong>
                {data.totals.followup_rate === null
                  ? '未定义'
                  : (data.totals.followup_rate * 100).toFixed(2) + '%'}
              </strong>
            </div>
          </div>
          {data.status === 'no_data' ? (
            <p>这个范围没有汇总记录，未用0填补，也没有生成贡献图。</p>
          ) : (
            <>
              <div className="charts">
                <article>
                  <h3>每日趋势 · 人次</h3>
                  <Chart
                    label="同范围每日筛查标记随访趋势，缺失日断开"
                    option={{
                      color: palette,
                      grid: { left: 65, right: 20, top: 30, bottom: 65 },
                      legend: { bottom: 0, textStyle: { color: '#526a65' } },
                      tooltip: { trigger: 'axis', renderMode: 'richText' },
                      xAxis: {
                        type: 'category',
                        data: dates.map((day) => day.slice(5)),
                        ...axis,
                      },
                      yAxis: { type: 'value', min: 0, ...axis },
                      series: metrics.map(([key, name]) => ({
                        type: 'line',
                        name,
                        connectNulls: false,
                        data: dates.map((day) => byDay.get(day)?.[key] ?? null),
                      })),
                    }}
                  />
                </article>
                <article>
                  <h3>各渠道统计 · 人次</h3>
                  <Chart
                    label="同范围各渠道计数"
                    option={{
                      color: palette,
                      grid: { left: 65, right: 20, top: 30, bottom: 65 },
                      legend: { bottom: 0, textStyle: { color: '#526a65' } },
                      tooltip: { trigger: 'axis', renderMode: 'richText' },
                      xAxis: {
                        type: 'category',
                        data: data.channels.map((row) => row.label),
                        ...axis,
                      },
                      yAxis: { type: 'value', min: 0, ...axis },
                      series: metrics.map(([key, name]) => ({
                        type: 'bar',
                        name,
                        data: data.channels.map((row) => row[key]),
                      })),
                    }}
                  />
                </article>
                <article>
                  <h3>年龄组筛查构成</h3>
                  <Chart
                    label="同范围年龄组筛查人次构成"
                    option={{
                      color: palette,
                      tooltip: {
                        trigger: 'item',
                        renderMode: 'richText',
                        formatter: '{b}: {c}人次（{d}%）',
                      },
                      legend: { bottom: 0, textStyle: { color: '#526a65' } },
                      series: [
                        {
                          type: 'pie',
                          radius: ['38%', '65%'],
                          stillShowZeroSum: false,
                          label: { show: false },
                          data: data.ages.map((row) => ({
                            name: row.label,
                            value: row.screenings,
                          })),
                        },
                      ],
                    }}
                  />
                </article>
              </div>
              <AttributionPanel
                key={JSON.stringify(applied) + data.source_details.sha256}
                scope={applied}
                expectedHash={data.source_details.sha256}
              />
            </>
          )}
          <p>{data.note}</p>
          <details>
            <summary>核对图表明细与来源</summary>
            <p>
              {data.source_details.provenance}；快照标识：
              {data.source_details.sha256}
            </p>
            {(
              [
                ['每日', data.daily],
                ['渠道', data.channels],
                ['年龄组', data.ages],
              ] as const
            ).map(([name, rows]) => (
              <table key={name}>
                <caption>{name}汇总</caption>
                <thead>
                  <tr>
                    <th>分组</th>
                    {metrics.map(([key, label]) => (
                      <th key={key}>{label}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.label}>
                      <td>{row.label}</td>
                      {metrics.map(([key]) => (
                        <td key={key}>{row[key]}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            ))}
          </details>
        </>
      )}
    </section>
  )
}
