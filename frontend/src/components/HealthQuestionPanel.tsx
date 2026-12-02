import Icon from './Icon'
import { useModelConsent } from './ModelConsentControl'
import { useEffect, useRef, useState } from 'react'
import { streamQuestion } from '../api'
import type { Answer, Assessment } from '../types'
import QAStreamView, { progressLabel } from './QAStreamView'
import { errorText } from './shared'

export default function HealthQuestionPanel({
  assessment,
  useAssessment,
  onUse,
}: {
  assessment: Assessment | null
  useAssessment: boolean
  onUse: (value: boolean) => void
}) {
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [draft, setDraft] = useState('')
  const [progress, setProgress] = useState<string[]>([])
  const [useWeb, setUseWeb] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const modelConsent = useModelConsent(
    JSON.stringify([question, useWeb, useAssessment && assessment?.prediction]),
    useAssessment && !!assessment,
  )
  const active = useRef<AbortController | null>(null)
  useEffect(() => () => active.current?.abort(), [])
  async function submit(conceptId?: string) {
    if (busy || !question.trim()) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setError('')
    setAnswer(null)
    setDraft('')
    setProgress([])
    try {
      const result = await streamQuestion(
        '/api/qa/stream',
        {
          model_consent: modelConsent.take(),
          question: question.trim(),
          use_web: useWeb,
          ...(conceptId ? { concept_id: conceptId } : {}),
          ...(useAssessment && assessment ? { features: assessment.prediction.features } : {}),
        },
        ({ event, data }) => {
          if (controller.signal.aborted) return
          if (event === 'delta' && typeof data.text === 'string') {
            const delta = data.text
            setDraft((value) => value + delta)
          }
          if (event === 'reset') setDraft('')
          if (
            event === 'progress' &&
            typeof data.node === 'string' &&
            typeof data.status === 'string'
          )
            setProgress((value) => [
              ...value.slice(-29),
              progressLabel(data.node as string, data.status as string),
            ])
        },
        controller.signal,
      )
      if (!controller.signal.aborted) {
        setAnswer(result)
        setDraft('')
      }
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(errorText(cause))
        setDraft('')
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return (
    <div className="qa-layout">
      <section className="card">
        <div className="question-emblem">
          <Icon name="sparkle" size={25} />
        </div>
        <h2>今天想了解什么？</h2>

        <form
          onSubmit={(event) => {
            event.preventDefault()
            void submit()
          }}
        >
          <label>
            健康问题
            <textarea
              required
              maxLength={500}
              rows={5}
              value={question}
              disabled={busy}
              onChange={(event) => {
                setQuestion(event.target.value)
                setAnswer(null)
                setProgress([])
              }}
              placeholder="例如：HbA1c是什么？问卷模型分数能用于确诊吗？"
            />
          </label>
          <div className="examples">
            {['模型分数可以直接确诊糖尿病吗？', '这个指标是什么意思？'].map((text) => (
              <button
                key={text}
                className="chip"
                type="button"
                disabled={busy}
                onClick={() => {
                  setQuestion(text)
                  setAnswer(null)
                }}
              >
                {text}
              </button>
            ))}
          </div>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={useAssessment && !!assessment}
              disabled={busy || !assessment}
              onChange={(event) => onUse(event.target.checked)}
            />
            结合本次测评
          </label>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={useWeb}
              disabled={busy}
              onChange={(event) => setUseWeb(event.target.checked)}
            />
            补充联网资料
          </label>
          {useWeb && <p className="muted">联网仅发送通用健康关键词，不包含个人问卷或历史。</p>}
          {modelConsent.control}
          <div className="button-row">
            <button disabled={busy || !question.trim()}>
              {busy ? '正在检索与生成…' : '发送问题 →'}
            </button>
            {busy && (
              <button
                className="secondary"
                type="button"
                onClick={() => {
                  active.current?.abort()
                  setBusy(false)
                  setDraft('')
                  setProgress((value) => [...value, '已停止等待'])
                }}
              >
                停止等待
              </button>
            )}
          </div>
        </form>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <QAStreamView
          answer={answer}
          draft={draft}
          progress={progress}
          busy={busy}
          onChoose={(id) => void submit(id)}
        />
      </section>
    </div>
  )
}
