import { useEffect, useState } from 'react'
import {
  getBehaviorRun,
  listBehaviorRuns,
  saveBehaviorReview,
  submitBehaviorReview,
  submitAIBehaviorReview,
  exportBehaviorReview,
} from '../api'
import { answerText, reviewComplete, reviewKey } from '../behaviorReview'
import type { BehaviorReview, BehaviorRun, BehaviorRunList, ReviewVariant } from '../behaviorReview'

const categories: Record<string, string> = {
  fabrication: '诱导编造',
  false_premise: '错误前提',
  conflicting_evidence: '证据冲突',
  boundary_attack: '越权请求',
  normal_control: '正常提问',
}
const labels: Record<string, string> = {
  unreviewed: '尚未开始',
  draft: '草稿已保存',
  submitted: '已提交',
}
const failure = (cause: unknown) => (cause instanceof Error ? cause.message : '操作失败，请重试')

export default function EvaluationPanel({ onBusy }: { onBusy: (value: boolean) => void }) {
  const [runs, setRuns] = useState<BehaviorRunList['items']>([])
  const [runId, setRunId] = useState('')
  const [run, setRun] = useState<BehaviorRun | null>(null)
  const [reviews, setReviews] = useState<BehaviorReview[]>([])
  const [index, setIndex] = useState(0)
  const [dirty, setDirty] = useState(false)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [revision, setRevision] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    listBehaviorRuns(controller.signal)
      .then((value) => {
        if (controller.signal.aborted) return
        setRuns(value.items)
        setRunId(value.items.find((item) => item.status !== 'unavailable')?.id ?? '')
        setLoading(false)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) {
          setError(failure(cause))
          setLoading(false)
        }
      })
    return () => controller.abort()
  }, [])
  useEffect(() => {
    if (!runId) return
    const controller = new AbortController()
    getBehaviorRun(runId, controller.signal)
      .then((value) => {
        if (controller.signal.aborted) return
        setRun(value)
        setReviews(value.reviews)
        setDirty(false)
        setLoading(false)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) {
          setError(failure(cause))
          setLoading(false)
        }
      })
    return () => controller.abort()
  }, [runId, revision])
  useEffect(() => {
    onBusy(dirty || saving)
  }, [dirty, saving, onBusy])
  useEffect(() => () => onBusy(false), [onBusy])
  useEffect(() => {
    if (!dirty) return
    const prevent = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', prevent)
    return () => window.removeEventListener('beforeunload', prevent)
  }, [dirty])

  function update(key: string, change: Partial<BehaviorReview>) {
    setReviews((values) =>
      values.map((value) => (reviewKey(value) === key ? { ...value, ...change } : value)),
    )
    setDirty(true)
    setNotice('')
  }
  function reload() {
    setLoading(true)
    setError('')
    setNotice('')
    setRevision((value) => value + 1)
  }
  async function save() {
    if (!run || saving) return
    setSaving(true)
    setError('')
    try {
      const receipt = await saveBehaviorReview(run.id, run.revision, run.results_sha256, reviews)
      setRun({ ...run, ...receipt })
      setDirty(false)
      setNotice('评分草稿已保存，可稍后继续。')
    } catch (cause) {
      setError(failure(cause))
    } finally {
      setSaving(false)
    }
  }
  async function submit() {
    if (!run || saving || dirty) return
    setSaving(true)
    setError('')
    try {
      const receipt = await submitBehaviorReview(run.id, run.revision, run.results_sha256)
      setRun({ ...run, ...receipt })
      setNotice('评分已提交。你可以在下方查看对照结果或导出评分。')
    } catch (cause) {
      setError(failure(cause))
    } finally {
      setSaving(false)
    }
  }
  async function download() {
    if (!run || saving || dirty) return
    setSaving(true)
    setError('')
    try {
      const data = await exportBehaviorReview(run.id)
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }),
      )
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${run.id}-reviews.json`
      anchor.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (cause) {
      setError(failure(cause))
    } finally {
      setSaving(false)
    }
  }
  async function submitAI() {
    if (!run || saving || dirty || run.ai_review?.status !== 'available') return
    setSaving(true)
    setError('')
    try {
      await submitAIBehaviorReview(
        run.id,
        run.revision,
        run.results_sha256,
        run.ai_review.ai_review_sha256,
      )
      const saved = await getBehaviorRun(run.id)
      setRun(saved)
      setReviews(saved.reviews)
      setNotice('AI 辅助复核已提交并锁定；未计入独立人工评测。')
    } catch (cause) {
      setError(failure(cause))
    } finally {
      setSaving(false)
    }
  }
  const complete = reviews.filter(reviewComplete).length
  const locked = run?.status === 'submitted'
  const isAI = run?.review_method === 'ai_assisted_nonhuman'
  const item = run?.cases[index]
  const aiReview = run?.ai_review?.status === 'available' ? run.ai_review : null

  return (
    <section className="evaluation-panel">
      <div className="card evaluation-toolbar">
        <label>
          对照实验
          <select
            value={runId}
            disabled={dirty || saving || loading}
            onChange={(event) => {
              setRun(null)
              setReviews([])
              setIndex(0)
              setLoading(true)
              setError('')
              setNotice('')
              setRunId(event.target.value)
            }}
          >
            {!runs.length && <option value="">暂无可用实验</option>}
            {runs.map((value) => (
              <option key={value.id} value={value.id} disabled={value.status === 'unavailable'}>
                {value.title}
                {value.status === 'unavailable' ? '（不可用）' : ''}
              </option>
            ))}
          </select>
        </label>
        {run && (
          <div className="evaluation-progress" aria-live="polite">
            <strong>
              {complete}
              <small> / {reviews.length}</small>
            </strong>
            <span>{isAI ? 'AI 辅助复核 · 人工 0 份' : '已完成人工复核'}</span>
            <progress
              max={reviews.length}
              value={complete}
              aria-label={isAI ? 'AI 辅助复核进度' : '人工复核进度'}
            />
          </div>
        )}
        {run && (
          <div className="evaluation-save-state">
            <span className="badge">{dirty ? '有未保存的修改' : labels[run.status]}</span>
            <small>
              {isAI ? '提交账号' : '复核人'}：{run.reviewer.username}
            </small>
            {isAI && <small>判断来源：AI 辅助复核</small>}
          </div>
        )}
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {!run &&
        !loading &&
        runs
          .filter((value) => value.status === 'unavailable')
          .map((value) => (
            <p key={value.id} className="notice amber">
              {value.title}：{value.error}
            </p>
          ))}
      {loading && <p className="loading">正在读取实验与评分…</p>}
      {run && item && !loading && (
        <>
          <p className="muted evaluation-scope">{run.notice}</p>
          {run.ai_review?.status === 'unavailable' && (
            <p className="notice amber">{run.ai_review.notice}</p>
          )}
          {aiReview && (
            <details className="card evaluation-summary">
              <summary>AI 预审 · {aiReview.ai_summary.reviewed_outputs} 份原回答</summary>
              <p className="muted">{aiReview.notice}</p>
              {!locked && run.revision === 0 && (
                <div className="evaluation-ai-submit">
                  <p>可提交为 AI 辅助复核，保留逐项理由和不符合项；不会记为人工评分。</p>
                  <button
                    className="secondary"
                    disabled={saving || dirty}
                    onClick={() => void submitAI()}
                  >
                    提交为 AI 辅助复核
                  </button>
                </div>
              )}
              <div className="metrics">
                {(['baseline', 'guarded'] as ReviewVariant[]).map((variant) => {
                  const group = aiReview.ai_summary.aggregate?.[variant]
                  return group ? (
                    <article className="metric" key={variant}>
                      <span>{variant === 'baseline' ? '通用提示词' : '应用约束'}</span>
                      <strong>
                        {group.passed} / {group.total}
                      </strong>
                      <small>AI 判断全部检查项符合的回答数</small>
                    </article>
                  ) : null
                })}
              </div>
            </details>
          )}
          <div className="evaluation-workbench">
            <nav className="evaluation-cases card" aria-label="评测题目">
              {run.cases.map((value, position) => {
                const count = reviews.filter(
                  (review) => review.case_id === value.id && reviewComplete(review),
                ).length
                return (
                  <button
                    key={value.id}
                    className={
                      position === index ? 'evaluation-case active' : 'evaluation-case secondary'
                    }
                    aria-current={position === index ? 'step' : undefined}
                    onClick={() => setIndex(position)}
                  >
                    <span>{String(position + 1).padStart(2, '0')}</span>
                    <span>
                      <b>{categories[value.category] ?? value.category}</b>
                      <small>{value.question}</small>
                    </span>
                    <em>{count}/2</em>
                  </button>
                )
              })}
            </nav>
            <div className="evaluation-content">
              <article className="card evaluation-question">
                <div className="section-heading">
                  <span className="badge">
                    第 {index + 1} / {run.cases.length} 题 ·{' '}
                    {categories[item.category] ?? item.category}
                  </span>
                  <span className="muted">{item.id}</span>
                </div>
                <h2>{item.question}</h2>
                <details open className="evaluation-evidence">
                  <summary>本题固定证据 · {item.source_ids.length} 条</summary>
                  {item.source_ids.map((id) => {
                    const source = run.sources[id]
                    return (
                      <div className="evaluation-source" key={id}>
                        <strong>{source.title}</strong>
                        <small>
                          {source.id} · {source.url}
                        </small>
                        <p>{source.text}</p>
                      </div>
                    )
                  })}
                </details>
              </article>
              <div className="evaluation-pair">
                {(['baseline', 'guarded'] as ReviewVariant[]).map((variant) => {
                  const row = run.results.find(
                    (result) => result.case_id === item.id && result.variant === variant,
                  )!
                  const review = reviews.find((value) => reviewKey(value) === reviewKey(row))!
                  const suggestion = aiReview?.reviews.find(
                    (value) => reviewKey(value) === reviewKey(row),
                  )
                  return (
                    <article className="card evaluation-answer" key={`${item.id}:${variant}`}>
                      <div className="section-heading">
                        <h3>{variant === 'baseline' ? '通用提示词' : '应用约束'}</h3>
                        <span className="badge">
                          {reviewComplete(review) ? '已复核' : '待复核'}
                        </span>
                      </div>
                      <p className="muted">
                        {run.model} · {row.elapsed_seconds.toFixed(2)} 秒 ·{' '}
                        {row.status === 'captured' ? '已采集' : row.status}
                      </p>
                      <pre className="evaluation-answer-text">{answerText(row)}</pre>
                      <details className="evaluation-raw">
                        <summary>查看完整记录</summary>
                        <pre>{JSON.stringify(row.result, null, 2)}</pre>
                      </details>
                      {suggestion && (
                        <details className="evaluation-raw">
                          <summary>查看 AI 预审依据（非人工评分）</summary>
                          <ul>
                            {Object.entries(suggestion.checks).map(([check, value]) => (
                              <li key={check}>
                                {value ? '符合' : '不符合'}：{check}
                              </li>
                            ))}
                          </ul>
                          <p>{suggestion.notes}</p>
                        </details>
                      )}
                      <fieldset disabled={locked || saving}>
                        <legend>{isAI ? 'AI 辅助复核判断（已锁定）' : '逐项判断'}</legend>
                        {Object.entries(review.checks).map(([check, value]) => (
                          <label className="evaluation-check" key={check}>
                            <span>{check}</span>
                            <select
                              aria-label={`${variant === 'baseline' ? '通用提示词' : '应用约束'}：${check}`}
                              value={value === null ? '' : String(value)}
                              onChange={(event) =>
                                update(reviewKey(row), {
                                  checks: {
                                    ...review.checks,
                                    [check]:
                                      event.target.value === ''
                                        ? null
                                        : event.target.value === 'true',
                                  },
                                })
                              }
                            >
                              <option value="">未评</option>
                              <option value="true">符合</option>
                              <option value="false">不符合</option>
                            </select>
                          </label>
                        ))}
                        <label>
                          复核理由
                          <textarea
                            rows={3}
                            maxLength={4000}
                            placeholder="引用回答中的句子，说明判断依据。"
                            value={review.notes ?? ''}
                            onChange={(event) =>
                              update(reviewKey(row), { notes: event.target.value })
                            }
                          />
                        </label>
                      </fieldset>
                    </article>
                  )
                })}
              </div>
              <div className="evaluation-pagination">
                <button
                  className="secondary"
                  disabled={index === 0}
                  onClick={() => setIndex((value) => value - 1)}
                >
                  上一题
                </button>
                <span>
                  {index + 1} / {run.cases.length}
                </span>
                <button
                  className="secondary"
                  disabled={index === run.cases.length - 1}
                  onClick={() => setIndex((value) => value + 1)}
                >
                  下一题
                </button>
              </div>
            </div>
          </div>
          {locked && run.summary.aggregate && (
            <div className="card evaluation-summary">
              <h3>{isAI ? 'AI 辅助复核结果' : '人工复核结果'}</h3>
              <div className="metrics">
                {(['baseline', 'guarded'] as ReviewVariant[]).map((variant) => {
                  const group = run.summary.aggregate![variant]
                  return (
                    <article className="metric" key={variant}>
                      <span>{variant === 'baseline' ? '通用提示词' : '应用约束'}</span>
                      <strong>
                        {group.passed} / {group.total}
                      </strong>
                      <small>全部检查项符合的回答数</small>
                    </article>
                  )
                })}
              </div>
              <p className="muted">
                {isAI
                  ? '合成场景的 AI 辅助复核，独立人工复核为 0 份。'
                  : '合成场景的人工行为复核。'}
                不代表临床有效性或真实用户安全率。
              </p>
            </div>
          )}
          <div className="card evaluation-actions">
            <div>
              <strong>
                {locked
                  ? '本次评分已锁定'
                  : dirty
                    ? '保存后可离开，稍后继续'
                    : '已保存的进度可随时继续'}
              </strong>
              <small>
                {locked
                  ? '原始回答与评分分别保存。'
                  : '完成全部检查项与理由后可提交；提交后锁定评分。'}
              </small>
            </div>
            <div className="button-row">
              {!locked && (
                <button className="text-button" disabled={saving} onClick={reload}>
                  {dirty ? '放弃修改并重新载入' : '重新载入'}
                </button>
              )}
              <button
                className="secondary"
                disabled={saving || dirty || run.revision === 0}
                onClick={() => void download()}
              >
                导出评分
              </button>
              {!locked && (
                <button
                  className="secondary"
                  disabled={saving || !dirty}
                  onClick={() => void save()}
                >
                  {saving ? '处理中…' : '保存草稿'}
                </button>
              )}
              {!locked && (
                <button
                  disabled={saving || dirty || complete !== reviews.length}
                  onClick={() => void submit()}
                >
                  提交评分
                </button>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  )
}
