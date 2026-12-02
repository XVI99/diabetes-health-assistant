import PersonalAnalysisPanel from './PersonalAnalysisPanel'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { EChartsCoreOption } from 'echarts/core'
import { assessmentDetail, compareAssessments, listHistory, removeAssessment } from '../api'
import type { AssessmentRecord, Comparison } from '../personalTypes'
import type { Field } from '../types'
import Chart from '../Chart'
import { errorText, fieldMeaning, Sources, timeText } from './shared'

export default function HistoryPanel({
  fields,
  onConversation,
}: {
  fields: Field[]
  onConversation: (id: string) => void
}) {
  const [rows, setRows] = useState<AssessmentRecord[]>([])
  const [offset, setOffset] = useState(0)
  const [revision, setRevision] = useState(0)
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  const [detailId, setDetailId] = useState('')
  const [detail, setDetail] = useState<AssessmentRecord | null>(null)
  const [pair, setPair] = useState({ left: '', right: '' })
  const [comparison, setComparison] = useState<Comparison | null>(null)
  const [comparing, setComparing] = useState(false)
  const [deleting, setDeleting] = useState('')
  const [deletingBusy, setDeletingBusy] = useState(false)
  const comparisonRequest = useRef<AbortController | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    setBusy(true)
    setError('')
    setRows([])
    setDetailId('')
    setDetail(null)
    setComparison(null)
    setComparing(false)
    setPair({ left: '', right: '' })
    setDeleting('')
    comparisonRequest.current?.abort()
    listHistory(offset, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setRows(value.items)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false)
      })
    return () => {
      controller.abort()
      comparisonRequest.current?.abort()
    }
  }, [offset, revision])
  useEffect(() => {
    const controller = new AbortController()
    setDetail(null)
    if (detailId)
      void assessmentDetail(detailId, controller.signal)
        .then((value) => {
          if (!controller.signal.aborted) setDetail(value)
        })
        .catch((cause: unknown) => {
          if (!controller.signal.aborted) setError(errorText(cause))
        })
    return () => controller.abort()
  }, [detailId])
  const chart = useMemo<EChartsCoreOption>(() => {
    const ordered = [...rows].reverse()
    const versions = [
      ...new Set(
        ordered.map(
          (row) =>
            `${row.result.prediction.model_version} / ${row.result.prediction.schema_version}`,
        ),
      ),
    ]
    return {
      tooltip: { trigger: 'axis', renderMode: 'richText' },
      legend: { bottom: 0, type: 'scroll' },
      grid: { left: 65, right: 20, bottom: 80 },
      xAxis: {
        type: 'category',
        data: ordered.map(
          (row) =>
            `${new Date(row.created_at).toLocaleTimeString('zh-CN')} · ${row.id.slice(0, 4)}`,
        ),
        axisLabel: { rotate: 25 },
      },
      yAxis: { type: 'value', name: '研究分数', min: 0, max: 1 },
      series: versions.map((version) => ({
        name: version,
        type: 'line',
        connectNulls: false,
        data: ordered.map((row) =>
          `${row.result.prediction.model_version} / ${row.result.prediction.schema_version}` ===
          version
            ? row.result.prediction.score
            : null,
        ),
      })),
    }
  }, [rows])
  async function compare(event: React.FormEvent) {
    event.preventDefault()
    if (!pair.left || !pair.right || pair.left === pair.right) return
    comparisonRequest.current?.abort()
    const controller = new AbortController()
    comparisonRequest.current = controller
    setComparing(true)
    setComparison(null)
    setError('')
    try {
      const value = await compareAssessments(pair.left, pair.right, controller.signal)
      if (!controller.signal.aborted) setComparison(value)
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause))
    } finally {
      if (!controller.signal.aborted) setComparing(false)
    }
  }
  async function remove() {
    setDeletingBusy(true)
    setError('')
    try {
      await removeAssessment(deleting)
      setRevision((value) => value + 1)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setDeletingBusy(false)
    }
  }
  return (
    <>
      <PersonalAnalysisPanel onOpenRecord={setDetailId} />
      <section className="card">
        <div className="section-heading">
          <div>
            <h2>已保存的测评</h2>
          </div>
          <button
            className="secondary"
            disabled={busy || deletingBusy}
            onClick={() => setRevision((value) => value + 1)}
          >
            刷新记录
          </button>
        </div>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {busy ? (
          <p className="loading">正在读取个人记录…</p>
        ) : !rows.length ? (
          <div className="empty">还没有测评记录。完成测评并保存后，会在这里显示。</div>
        ) : (
          <>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>时间与编号</th>
                    <th>研究分数</th>
                    <th>模型 / 字段版本</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((row) => (
                    <tr key={row.id}>
                      <td>
                        {timeText(row.created_at)}
                        <small className="record-id">{row.id.slice(0, 8)}</small>
                      </td>
                      <td>{row.result.prediction.score.toFixed(4)}</td>
                      <td>
                        {row.result.prediction.model_version}
                        <br />
                        <small>{row.result.prediction.schema_version}</small>
                      </td>
                      <td>
                        <div className="row-actions">
                          <button className="secondary" onClick={() => setDetailId(row.id)}>
                            查看详情
                          </button>
                          <button
                            className="secondary danger"
                            disabled={deletingBusy}
                            onClick={() => setDeleting(row.id)}
                          >
                            删除
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <h3>当前页的研究分数</h3>
            <p className="muted">仅展示当前页记录，按版本分别绘制，不是临床风险趋势。</p>
            <Chart option={chart} label="当前页已保存测评的研究分数图" />
          </>
        )}
        <div className="pagination">
          <button
            className="secondary"
            disabled={busy || deletingBusy || offset === 0}
            onClick={() => setOffset((value) => Math.max(0, value - 20))}
          >
            上一页
          </button>
          <span>第 {offset / 20 + 1} 页</span>
          <button
            className="secondary"
            disabled={busy || deletingBusy || rows.length < 20}
            onClick={() => setOffset((value) => value + 20)}
          >
            下一页
          </button>
        </div>
        {deleting && (
          <div className="notice amber" role="alert">
            <p>
              确认删除记录 {deleting.slice(0, 8)}？已关联会话将解除这次测评的关联，既有消息仍保留。
            </p>
            <div className="button-row">
              <button className="secondary" disabled={deletingBusy} onClick={() => setDeleting('')}>
                取消删除
              </button>
              <button className="danger" disabled={deletingBusy} onClick={() => void remove()}>
                确认删除这次测评
              </button>
            </div>
          </div>
        )}
      </section>
      {detailId && (
        <section className="card">
          <div className="section-heading">
            <h2>测评详情</h2>
            <button className="secondary" onClick={() => setDetailId('')}>
              关闭详情
            </button>
          </div>
          {!detail ? (
            <p>正在读取详情…</p>
          ) : (
            <>
              <p className="muted">
                {timeText(detail.created_at)} · {detail.id.slice(0, 8)}
              </p>
              <div className="score-row">
                <strong className="score">{detail.result.prediction.score.toFixed(4)}</strong>
                <p>{detail.result.prediction.notice}</p>
              </div>
              <p className="muted">
                模型：{detail.result.prediction.model_version} · 字段：
                {detail.result.prediction.schema_version}
              </p>
              <div className="review-grid">
                {detail.result.questionnaire.map((item) => (
                  <div key={item.name}>
                    <span>{item.label}</span>
                    <strong>{item.meaning}</strong>
                  </div>
                ))}
              </div>
              {detail.result.advice.content ? (
                <>
                  <h3>当时保存的健康教育建议</h3>
                  <p>{detail.result.advice.content.summary}</p>
                  <ul>
                    {detail.result.advice.content.recommendations.map((text, index) => (
                      <li key={index}>{text}</li>
                    ))}
                  </ul>
                  <h4>可与医生讨论的问题</h4>
                  <ul>
                    {detail.result.advice.content.follow_up.map((text, index) => (
                      <li key={index}>{text}</li>
                    ))}
                  </ul>
                  <Sources sources={detail.result.advice.evidence} />
                </>
              ) : (
                <p className="notice">该次建议未生成：{detail.result.advice.message}</p>
              )}
              <button onClick={() => onConversation(detail.id)}>基于这次测评创建会话 →</button>
            </>
          )}
        </section>
      )}
      {rows.length >= 2 && (
        <section className="card">
          <h2>比较两次测评</h2>
          <p className="muted">从当前页选两条记录；后减前，版本不同时不计算分数差。</p>
          <form className="compare-form" onSubmit={(event) => void compare(event)}>
            {(['left', 'right'] as const).map((side, index) => (
              <label key={side}>
                {index ? '后一次记录' : '前一次记录'}
                <select
                  required
                  disabled={comparing}
                  value={pair[side]}
                  onChange={(event) => {
                    setPair((value) => ({ ...value, [side]: event.target.value }))
                    setComparison(null)
                  }}
                >
                  <option value="">请选择记录</option>
                  {rows.map((row) => (
                    <option value={row.id} key={row.id}>
                      {timeText(row.created_at)} · {row.id.slice(0, 8)} ·{' '}
                      {row.result.prediction.score.toFixed(4)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <button disabled={comparing || !pair.left || !pair.right || pair.left === pair.right}>
              {comparing ? '正在比较…' : '比较所选记录'}
            </button>
          </form>
          {comparison && (
            <div className="comparison-result">
              <p>
                <strong>
                  {comparison.comparable && comparison.score_delta !== null
                    ? `研究分数变化：${comparison.score_delta >= 0 ? '+' : ''}${comparison.score_delta.toFixed(4)}`
                    : '版本不一致，分数不可直接比较'}
                </strong>
              </p>
              <p className="muted">{comparison.notice}</p>
              {comparison.changes.length ? (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>字段</th>
                        <th>前一次</th>
                        <th>后一次</th>
                      </tr>
                    </thead>
                    <tbody>
                      {comparison.changes.map((item) => {
                        const field = fields.find((field) => field.name === item.field)
                        return (
                          <tr key={item.field}>
                            <td>{field?.label ?? item.field}</td>
                            <td>
                              {comparison.comparable
                                ? fieldMeaning(field, item.before)
                                : String(item.before)}
                            </td>
                            <td>
                              {comparison.comparable
                                ? fieldMeaning(field, item.after)
                                : String(item.after)}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p>问卷字段没有变化。</p>
              )}
            </div>
          )}
        </section>
      )}
    </>
  )
}
