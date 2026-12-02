import { useEffect, useMemo, useRef, useState } from 'react'
import type { EChartsCoreOption } from 'echarts/core'
import { getPersonalAnalyticsCatalog, planPersonalAnalysis, queryPersonalAnalysis } from '../api'
import Chart from '../Chart'
import type {
  PersonalAnalysisPlan,
  PersonalAnalysisResult,
  PersonalAnalyticsCatalog,
} from '../personalAnalyticsTypes'
import { errorText, timeText } from './shared'

function shanghaiDay(stamp: Date) {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(stamp)
}
function initialPlan(): PersonalAnalysisPlan {
  const now = new Date()
  return {
    action: 'trend',
    metric: 'BMI',
    start: shanghaiDay(new Date(now.getTime() - 29 * 86400000)),
    end: shanghaiDay(now),
    group_by: 'day',
    limit: 20,
    offset: 0,
  }
}
const numberText = (value: number | undefined | null) =>
  value === undefined || value === null ? '—' : value.toFixed(4)
const actions = { records: '查询记录', trend: '趋势分析', summary: '统计摘要', compare: '变化对比' }

export default function PersonalAnalysisPanel({
  onOpenRecord,
}: {
  onOpenRecord: (id: string) => void
}) {
  const [catalog, setCatalog] = useState<PersonalAnalyticsCatalog | null>(null)
  const [question, setQuestion] = useState('')
  const [plan, setPlan] = useState<PersonalAnalysisPlan>(initialPlan)
  const [result, setResult] = useState<PersonalAnalysisResult | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [selectedRecords, setSelectedRecords] = useState<string[]>([])
  const [needsClarification, setNeedsClarification] = useState(false)
  const [busy, setBusy] = useState(false)
  const conditions = useRef<HTMLDetailsElement>(null)
  const active = useRef<AbortController | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    getPersonalAnalyticsCatalog(controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setCatalog(value)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
    return () => {
      controller.abort()
      active.current?.abort()
    }
  }, [])
  function change(patch: Partial<PersonalAnalysisPlan>) {
    setNeedsClarification(false)
    setPlan((value) => ({ ...value, ...patch, offset: 0 }))
    setResult(null)
    setNotice('条件已修改，请核对后查询。')
  }
  async function parse() {
    if (conditions.current) conditions.current.open = true
    if (busy || !question.trim()) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const response = await planPersonalAnalysis(question.trim(), controller.signal)
      if (controller.signal.aborted) return
      if (response.status === 'needs_clarification') {
        setNeedsClarification(true)
        setNotice(response.message)
      } else {
        setNeedsClarification(false)
        setPlan(response.plan)
        setNotice(response.message ?? '已解析，请核对下方条件后执行。')
      }
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  async function run(selected = plan) {
    if (busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setError('')
    setResult(null)
    setSelectedRecords([])
    try {
      const response = await queryPersonalAnalysis(selected, controller.signal)
      if (controller.signal.aborted) return
      if (response.status === 'needs_clarification') setNotice(response.message)
      else {
        setResult(response)
        setPlan(response.plan)
        setNotice('已完成本地分析，个人记录未发送给模型服务。')
      }
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  const chart = useMemo<EChartsCoreOption>(() => {
    const trends = result?.trend ?? []
    const periods = [...new Set(trends.map((row) => row.period ?? ''))]
    const versions = [...new Set(trends.map((row) => row.version))]
    const categorical = trends.some((row) => row.distribution)
    const codes = [
      ...new Set(trends.flatMap((row) => row.distribution?.map((item) => item.value) ?? [])),
    ]
    const series = categorical
      ? versions.flatMap((version) =>
          codes.map((code) => ({
            name: `${version} · ${trends.flatMap((row) => row.distribution ?? []).find((item) => item.value === code)?.label ?? code}`,
            type: 'line',
            connectNulls: false,
            data: periods.map((period) => {
              const row = trends.find((item) => item.period === period && item.version === version)
              return row
                ? (row.distribution?.find((item) => item.value === code)?.ratio ?? 0) * 100
                : null
            }),
          })),
        )
      : versions.map((version) => ({
          name: version,
          type: 'line',
          connectNulls: false,
          data: periods.map((period) => {
            const row = trends.find((item) => item.period === period && item.version === version)
            return row ? (row.mean ?? row.value ?? null) : null
          }),
        }))
    return {
      tooltip: { trigger: 'axis', renderMode: 'richText' },
      legend: { type: 'scroll', bottom: 0 },
      grid: { left: 70, right: 25, bottom: 90 },
      xAxis: { type: 'category', data: periods, axisLabel: { rotate: 25 } },
      yAxis: {
        type: 'value',
        name: categorical
          ? '选项比例(%)'
          : result?.metric === 'count'
            ? '记录数'
            : `${result?.label ?? ''}均值`,
      },
      series,
    }
  }, [result])
  const contributionChart = useMemo<EChartsCoreOption>(
    () => ({
      tooltip: { trigger: 'axis', renderMode: 'richText' },
      grid: { left: 145, right: 35, bottom: 45 },
      xAxis: { type: 'value', name: '模型分数贡献' },
      yAxis: {
        type: 'category',
        inverse: true,
        data: result?.explanation?.items?.map((item) => item.label) ?? [],
      },
      series: [
        { type: 'bar', data: result?.explanation?.items?.map((item) => item.contribution) ?? [] },
      ],
    }),
    [result],
  )
  return (
    <section className="card">
      <h2>记录分析</h2>
      <p className="muted">用一句话查询自己的记录，也可以手动选择范围。</p>
      {catalog && (
        <details className="inline-help">
          <summary>查询范围说明</summary>
          <p>
            {catalog.notice} 单次最多 {catalog.max_days} 天、{catalog.max_records} 条。
          </p>
        </details>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <label>
        用一句话查询个人记录
        <textarea
          maxLength={500}
          placeholder="例如：最近一个月的 BMI 有什么变化？"
          value={question}
          disabled={busy}
          onChange={(event) => setQuestion(event.target.value)}
        />
      </label>
      <div className="examples">
        {[
          '最近30天的测评记录',
          '最近一个月BMI趋势，按周统计',
          '本月和上月的模型分数对比',
          '为什么最近两次测评分数变了？',
        ].map((text) => (
          <button
            className="chip"
            type="button"
            disabled={busy}
            key={text}
            onClick={() => {
              setQuestion(text)
              setNotice('点击“解析问题”更新下方条件。')
            }}
          >
            {text}
          </button>
        ))}
      </div>
      <button
        className="secondary"
        type="button"
        disabled={busy || !question.trim() || !catalog}
        onClick={() => void parse()}
      >
        解析问题
      </button>
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <details ref={conditions} className="query-conditions">
        <summary>查询条件与筛选</summary>{' '}
        <form
          onSubmit={(event) => {
            event.preventDefault()
            void run()
          }}
        >
          <fieldset disabled={busy || !catalog}>
            <legend>确认查询条件</legend>
            <div className="field-grid">
              <label>
                分析方式
                <select
                  value={plan.action}
                  onChange={(event) =>
                    change({
                      action: event.target.value as PersonalAnalysisPlan['action'],
                      baseline_start: null,
                      baseline_end: null,
                      record_ids: [],
                      explain: false,
                    })
                  }
                >
                  {Object.entries(actions).map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                分析指标
                <select
                  value={plan.metric}
                  onChange={(event) => change({ metric: event.target.value })}
                >
                  {catalog?.metrics.map((item) => (
                    <option key={item.name} value={item.name}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                开始日期
                <input
                  type="date"
                  required
                  value={plan.start}
                  max={plan.end}
                  onChange={(event) => change({ start: event.target.value })}
                />
              </label>
              <label>
                结束日期
                <input
                  type="date"
                  required
                  value={plan.end}
                  min={plan.start}
                  max={shanghaiDay(new Date())}
                  onChange={(event) => change({ end: event.target.value })}
                />
              </label>
              <label>
                统计粒度
                <select
                  value={plan.group_by}
                  onChange={(event) =>
                    change({ group_by: event.target.value as PersonalAnalysisPlan['group_by'] })
                  }
                >
                  <option value="day">按天</option>
                  <option value="week">按周（周一开始）</option>
                  <option value="month">按月</option>
                </select>
              </label>
            </div>
            {plan.action === 'compare' && (
              <>
                <label className="checkbox">
                  <input
                    type="checkbox"
                    checked={!!plan.baseline_start}
                    onChange={(event) =>
                      change({
                        baseline_start: event.target.checked ? plan.start : null,
                        baseline_end: event.target.checked ? plan.start : null,
                        record_ids: [],
                        explain: false,
                      })
                    }
                  />
                  比较两个时间段（未选时比较范围内最近两次记录）
                </label>
                {plan.baseline_start && (
                  <div className="field-grid">
                    <label>
                      对照期开始
                      <input
                        type="date"
                        required
                        value={plan.baseline_start}
                        onChange={(event) => change({ baseline_start: event.target.value })}
                      />
                    </label>
                    <label>
                      对照期结束
                      <input
                        type="date"
                        required
                        value={plan.baseline_end ?? ''}
                        max={plan.start}
                        onChange={(event) => change({ baseline_end: event.target.value })}
                      />
                    </label>
                  </div>
                )}
                {!!plan.record_ids?.length && (
                  <p>
                    已选择两条记录对比。
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => change({ record_ids: [] })}
                    >
                      改为范围内最近两次
                    </button>
                  </p>
                )}
                {!plan.baseline_start && (
                  <label className="checkbox">
                    <input
                      type="checkbox"
                      checked={!!plan.explain}
                      onChange={(event) => change({ explain: event.target.checked })}
                    />
                    计算同版本模型的输入变化贡献（本地近似Shapley，不是医学病因）
                  </label>
                )}
              </>
            )}
            <button disabled={busy || !catalog || needsClarification}>
              {busy ? '正在分析…' : '按以上条件查询'}
            </button>
          </fieldset>
        </form>
      </details>
      {busy && (
        <button
          type="button"
          className="secondary"
          onClick={() => {
            active.current?.abort()
            setBusy(false)
            setNotice('已停止等待；本次分析只读，不保存或修改测评。')
          }}
        >
          停止等待
        </button>
      )}
      {result && (
        <>
          <h3>分析摘要</h3>
          <p className="answer-text">{result.summary}</p>
          <p className="muted">
            有效{result.record_count}条 / 读取{result.scanned_count}条 / 排除{result.excluded_count}
            条；上海时区，按保存时间统计。
          </p>
          {result.warnings.map((text) => (
            <p className="notice amber" key={text}>
              {text}
            </p>
          ))}
          {result.groups.map((group) => (
            <div className="notice" key={group.version}>
              <strong>
                {group.version} · {group.count}条
              </strong>
              {group.distribution ? (
                <ul>
                  {group.distribution.map((item) => (
                    <li key={item.value}>
                      {item.label}：{item.count}条（{(item.ratio * 100).toFixed(1)}%）
                    </li>
                  ))}
                </ul>
              ) : (
                <p>
                  {result.metric === 'count'
                    ? `记录数：${group.count}`
                    : `均值 ${numberText(group.mean)}；最小 ${numberText(group.min)}；最大 ${numberText(group.max)}`}
                </p>
              )}
            </div>
          ))}
          {!!result.trend.length && (
            <>
              <h3>所选时间段趋势</h3>
              <p className="muted">
                统计全部命中记录；不同模型分开绘图；没有记录的日期不填零。BMI等数值显示均值，分类问卷显示选项比例。
              </p>
              <Chart option={chart} label="个人所选时间范围的指标趋势" />
            </>
          )}
          {result.plan.action === 'records' && (
            <>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>选择对比</th>
                      <th>保存时间</th>
                      <th>BMI</th>
                      <th>研究分数 / 模型</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.records.map((row) => (
                      <tr key={row.id}>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`选择记录 ${row.id.slice(0, 8)} 对比`}
                            checked={selectedRecords.includes(row.id)}
                            disabled={
                              busy ||
                              (!selectedRecords.includes(row.id) && selectedRecords.length >= 2)
                            }
                            onChange={(event) =>
                              setSelectedRecords((value) =>
                                event.target.checked
                                  ? [...value, row.id]
                                  : value.filter((id) => id !== row.id),
                              )
                            }
                          />
                        </td>
                        <td>{timeText(row.created_at)}</td>
                        <td>{row.features.BMI}</td>
                        <td>
                          {numberText(row.score)} / {row.model_version}
                        </td>
                        <td>
                          <button className="secondary" onClick={() => onOpenRecord(row.id)}>
                            查看详情
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <button
                type="button"
                disabled={busy || selectedRecords.length !== 2}
                onClick={() => {
                  setPlan({
                    ...result.plan,
                    action: 'compare',
                    metric: 'score',
                    record_ids: selectedRecords,
                    explain: true,
                    offset: 0,
                  })
                  setResult(null)
                  setNotice(
                    '已选择两条本人记录，按保存时间排序；请核对条件后查询并计算同版本模型贡献。',
                  )
                }}
              >
                对比选中两条记录并计算模型贡献
              </button>
              <div className="button-row">
                <button
                  className="secondary"
                  disabled={busy || !result.pagination.offset}
                  onClick={() =>
                    void run({ ...result.plan, offset: Math.max(0, result.pagination.offset - 20) })
                  }
                >
                  上一页查询记录
                </button>
                <span>共{result.pagination.total}条</span>
                <button
                  className="secondary"
                  disabled={busy || result.pagination.offset + 20 >= result.pagination.total}
                  onClick={() =>
                    void run({ ...result.plan, offset: result.pagination.offset + 20 })
                  }
                >
                  下一页查询记录
                </button>
              </div>
            </>
          )}
          {result.comparison && (
            <>
              <h3>变化对比</h3>
              <p>{result.comparison.message ?? result.comparison.notice}</p>
              {result.comparison.before && result.comparison.after && (
                <p>
                  {timeText(result.comparison.before.created_at)} →{' '}
                  {timeText(result.comparison.after.created_at)}；分数差：
                  {result.comparison.comparable
                    ? numberText(result.comparison.score_delta)
                    : '版本不同，不计算'}
                </p>
              )}
              {!!result.comparison.changes?.length && (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>问卷项目</th>
                        <th>前一次</th>
                        <th>后一次</th>
                      </tr>
                    </thead>
                    <tbody>
                      {result.comparison.changes.map((item) => (
                        <tr key={item.field}>
                          <td>{item.label}</td>
                          <td>{item.before_label}</td>
                          <td>{item.after_label}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {result.comparison.items?.map((item) => (
                <div key={item.version} className="notice">
                  <strong>{item.version}</strong>
                  {item.distribution ? (
                    <ul>
                      {item.distribution.map((row) => (
                        <li key={row.label}>
                          {row.label}：{(row.baseline_ratio * 100).toFixed(1)}% →{' '}
                          {(row.report_ratio * 100).toFixed(1)}%，变化{(row.delta * 100).toFixed(1)}
                          个百分点
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p>
                      对照期 {numberText(item.baseline)} → 报告期 {numberText(item.report)}，变化{' '}
                      {numberText(item.delta)}
                    </p>
                  )}
                </div>
              ))}
              {!!result.comparison.unmatched_versions?.length && (
                <p className="notice amber">
                  以下版本只出现在一个时期，未跨版本计算差值：
                  {result.comparison.unmatched_versions.join('、')}
                </p>
              )}
            </>
          )}
          {result.explanation && (
            <>
              <h3>模型分数变化贡献</h3>
              {result.explanation.status === 'available' ? (
                <>
                  <Chart option={contributionChart} label="两次测评输入变化对模型分数的贡献" />
                  <p>
                    模型分数差 {numberText(result.explanation.score_delta)}；贡献合计{' '}
                    {numberText(result.explanation.contribution_sum)}；对账残差{' '}
                    {result.explanation.residual?.toExponential(2)}。
                  </p>
                  <p className="muted">{result.explanation.notice}</p>
                </>
              ) : (
                <p className="notice">{result.explanation.message}</p>
              )}
            </>
          )}
        </>
      )}
    </section>
  )
}
