import { useEffect, useMemo, useRef, useState } from 'react'
import type { EChartsCoreOption } from 'echarts/core'
import { getDashboard } from './api'
import type { Dashboard } from './types'
import Chart from './Chart'

const number = (value: number) => value.toLocaleString('zh-CN')
const percent = (value: number | null) => (value === null ? '—' : `${(value * 100).toFixed(1)}%`)
export default function DashboardPage() {
  const root = useRef<HTMLElement>(null)
  const [range, setRange] = useState({ start: '', end: '' })
  const [selection, setSelection] = useState({ start: '', end: '', revision: 0 })
  const [data, setData] = useState<Dashboard | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [full, setFull] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    getDashboard(selection.start, selection.end, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) {
          setData(value)
          setRange({ start: value.period.start ?? '', end: value.period.end ?? '' })
          setBusy(false)
        }
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) {
          setError(cause instanceof Error ? cause.message : '大屏读取失败')
          setBusy(false)
        }
      })
    return () => controller.abort()
  }, [selection])
  useEffect(() => {
    const changed = () => setFull(document.fullscreenElement === root.current)
    document.addEventListener('fullscreenchange', changed)
    return () => document.removeEventListener('fullscreenchange', changed)
  }, [])
  const options = useMemo(() => {
    if (!data) return null
    const colors = ['#127d70', '#e4aa48', '#5687c5']
    const counts = [
      ['screenings', '筛查人次'],
      ['marked', '待复核标记'],
      ['followups', '随访记录'],
    ] as const
    const common = {
      color: colors,
      tooltip: { trigger: 'axis', renderMode: 'richText' },
      legend: { bottom: 0, textStyle: { color: '#526a65' } },
      grid: { left: 58, right: 20, top: 28, bottom: 65 },
      yAxis: { type: 'value', minInterval: 1, splitLine: { lineStyle: { color: '#edf1ef' } } },
    }
    return {
      trend: {
        ...common,
        xAxis: {
          type: 'category',
          data: data.daily.map((row) => row.label.slice(5)),
          boundaryGap: false,
        },
        series: counts.map(([key, name]) => ({
          name,
          type: 'line',
          data: data.daily.map((row) => row[key]),
          showSymbol: data.daily.length < 8,
          lineStyle: { width: 2.5 },
        })),
      },
      channels: {
        ...common,
        xAxis: { type: 'category', data: data.channels.map((row) => row.label) },
        series: counts.map(([key, name]) => ({
          name,
          type: 'bar',
          data: data.channels.map((row) => row[key]),
          barMaxWidth: 26,
          itemStyle: { borderRadius: [4, 4, 0, 0] },
        })),
      },
      ages: {
        color: ['#127d70', '#78b9a7', '#d7e7dd'],
        tooltip: { trigger: 'item', renderMode: 'richText' },
        legend: { bottom: 0 },
        series: [
          {
            type: 'pie',
            radius: ['42%', '68%'],
            center: ['50%', '44%'],
            label: { show: false },
            data: data.ages.map((row) => ({ name: row.label, value: row.screenings })),
          },
        ],
      },
    } as Record<string, EChartsCoreOption>
  }, [data])
  function refresh(start = range.start, end = range.end) {
    setBusy(true)
    setData(null)
    setError('')
    setSelection((previous) => ({ start, end, revision: previous.revision + 1 }))
  }
  async function fullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await root.current?.requestFullscreen()
    } catch {
      setError('浏览器未允许全屏，请使用浏览器的全屏功能。')
    }
  }
  return (
    <section ref={root} className="dashboard-page">
      <div className="section-heading">
        <div>
          <span className="eyebrow">SCREENING OVERVIEW</span>
          <h2>筛查与随访总览</h2>
        </div>
        <button className="secondary" onClick={() => void fullscreen()}>
          {full ? '退出全屏' : '全屏展示'}
        </button>
      </div>
      <div className="notice amber">
        <strong>合成演示数据</strong>
        <span>用于核对统计和图表，不代表真实患者或机构业务。</span>
      </div>
      <form
        className="filter-bar"
        onSubmit={(event) => {
          event.preventDefault()
          refresh()
        }}
      >
        <label>
          开始日期
          <input
            required
            type="date"
            value={range.start}
            onChange={(event) => setRange({ ...range, start: event.target.value })}
          />
        </label>
        <label>
          结束日期（含当天）
          <input
            required
            type="date"
            value={range.end}
            min={range.start}
            onChange={(event) => setRange({ ...range, end: event.target.value })}
          />
        </label>
        <button disabled={busy}>应用日期</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => refresh('', '')}>
          全部演示日期
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {busy && (
        <div className="loading" role="status">
          正在汇总演示数据…
        </div>
      )}
      {data && options && (
        <>
          <div className="metrics">
            {[
              ['筛查人次', number(data.totals.screenings), '按筛查队列日期累计'],
              ['待复核标记', number(data.totals.marked), '不代表确诊或临床风险等级'],
              ['随访记录', number(data.totals.followups), '所选队列的随访记录累计'],
              ['随访记录比例', percent(data.totals.followup_rate), '随访记录 ÷ 待复核标记'],
            ].map(([title, value, note]) => (
              <article className="metric" key={title}>
                <span>{title}</span>
                <strong>{value}</strong>
                <small>{note}</small>
              </article>
            ))}
          </div>
          <p className="muted">
            统计区间：{data.period.start ?? '无'} — {data.period.end ?? '无'} · 数据覆盖：
            {data.available_period.start ?? '无'} — {data.available_period.end ?? '无'}
          </p>
          {!data.daily.length ? (
            <div className="empty" role="status">
              <h3>所选日期没有演示记录</h3>
              <p>请调整日期范围；比例未定义时显示“—”。</p>
            </div>
          ) : (
            <div className="chart-grid">
              <article className="card trend">
                <h3>每日筛查与随访趋势</h3>
                <p className="muted">单位：人次，三条曲线使用相同日期范围</p>
                <Chart option={options.trend} label="每日筛查、待复核标记和随访记录折线图" />
              </article>
              <article className="card">
                <h3>各渠道人次对比</h3>
                <Chart option={options.channels} label="社区、线上和门诊渠道柱状图" />
              </article>
              <article className="card">
                <h3>年龄组筛查分布</h3>
                {data.totals.screenings > 0 ? (
                  <Chart option={options.ages} label="不同年龄组筛查人次环形图" />
                ) : (
                  <p>没有可用于构成图的筛查记录。</p>
                )}
              </article>
            </div>
          )}
          <p className="footnote">{data.note}</p>
          <details className="card details">
            <summary>查看数据明细与口径</summary>
            {(
              [
                ['每日', data.daily],
                ['渠道', data.channels],
                ['年龄组', data.ages],
              ] as const
            ).map(([label, rows]) => (
              <div className="table-wrap" key={label}>
                <table>
                  <caption>{label}汇总 · 人次</caption>
                  <thead>
                    <tr>
                      <th>{label}</th>
                      <th>筛查</th>
                      <th>待复核标记</th>
                      <th>随访记录</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => (
                      <tr key={row.label}>
                        <td>{row.label}</td>
                        <td>{number(row.screenings)}</td>
                        <td>{number(row.marked)}</td>
                        <td>{number(row.followups)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
          </details>
        </>
      )}
    </section>
  )
}
