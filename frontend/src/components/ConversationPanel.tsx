import { useModelConsent } from './ModelConsentControl'
import { useEffect, useRef, useState } from 'react'
import {
  listConversations,
  listHistory,
  listMessages,
  newConversation,
  removeConversation,
  streamQuestion,
} from '../api'
import type { AssessmentRecord, ChatMessage, Conversation } from '../personalTypes'
import { errorText, Sources, timeText } from './shared'
import FeedbackBox from './FeedbackBox'
import QAStreamView, { progressLabel } from './QAStreamView'
import type { Answer } from '../types'

export default function ConversationPanel({
  initialAssessment,
}: {
  initialAssessment: string | null
}) {
  const [rows, setRows] = useState<Conversation[]>([])
  const [records, setRecords] = useState<AssessmentRecord[]>([])
  const [recordOffset, setRecordOffset] = useState(0)
  const [recordBusy, setRecordBusy] = useState(false)
  const [offset, setOffset] = useState(0)
  const [revision, setRevision] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [active, setActive] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [messageOffset, setMessageOffset] = useState(0)
  const [loading, setLoading] = useState(false)
  const [sending, setSending] = useState(false)
  const [title, setTitle] = useState('健康问答')
  const [binding, setBinding] = useState(initialAssessment ?? '')
  const [question, setQuestion] = useState('')
  const [useWeb, setUseWeb] = useState(false)
  const [draft, setDraft] = useState('')
  const [progress, setProgress] = useState<string[]>([])
  const [clarification, setClarification] = useState<Answer | null>(null)
  const pendingQuestion = useRef('')
  const [deleting, setDeleting] = useState(false)
  const turn = useRef<AbortController | null>(null)
  const activeId = useRef('')
  const modelConsent = useModelConsent(
    JSON.stringify([active?.id, active?.revision, question, useWeb, clarification?.status]),
    !!active?.assessment_id,
    !!active?.revision,
  )
  useEffect(() => {
    const controller = new AbortController()
    setBusy(true)
    setError('')
    listConversations(offset, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setRows(value.items)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false)
      })
    return () => controller.abort()
  }, [offset, revision])
  useEffect(() => {
    const controller = new AbortController()
    setRecordBusy(true)
    listHistory(recordOffset, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setRecords(value.items)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setRecordBusy(false)
      })
    return () => controller.abort()
  }, [recordOffset])
  useEffect(() => {
    const controller = new AbortController()
    setMessages([])
    if (active?.id) {
      setLoading(true)
      listMessages(active.id, messageOffset, controller.signal)
        .then((value) => {
          if (!controller.signal.aborted) setMessages(value.items)
        })
        .catch((cause: unknown) => {
          if (!controller.signal.aborted) setError(errorText(cause))
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false)
        })
    }
    return () => controller.abort()
  }, [active?.id, messageOffset, revision])
  useEffect(() => () => turn.current?.abort(), [])
  function select(value: Conversation | null) {
    turn.current?.abort()
    activeId.current = value?.id ?? ''
    setActive(value)
    setSending(false)
    setQuestion('')
    setDraft('')
    setProgress([])
    setClarification(null)
    setMessageOffset(0)
    setMessages([])
    setDeleting(false)
    setError('')
  }
  async function create(event: React.FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const value = await newConversation(title.trim(), binding || null)
      select(value)
      setOffset(0)
      setRevision((value) => value + 1)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function send(event?: React.FormEvent, conceptId?: string) {
    event?.preventDefault()
    const text = conceptId ? pendingQuestion.current : question.trim()
    if (!active || !text || sending) return
    const id = active.id
    const controller = new AbortController()
    turn.current = controller
    setSending(true)
    setError('')
    setDraft('')
    setProgress([])
    setClarification(null)
    pendingQuestion.current = text
    try {
      const answer = await streamQuestion(
        `/api/me/conversations/${encodeURIComponent(id)}/messages/stream`,
        {
          model_consent: modelConsent.take(),
          question: text,
          use_web: useWeb,
          ...(conceptId ? { concept_id: conceptId } : {}),
        },
        ({ event, data }) => {
          if (controller.signal.aborted || activeId.current !== id) return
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
      if (!controller.signal.aborted && activeId.current === id) {
        setDraft('')
        if (answer.status === 'needs_clarification') setClarification(answer)
      }
      const latest = await listConversations(offset, controller.signal)
      if (!controller.signal.aborted && activeId.current === id) {
        setDraft('')
        setQuestion('')
        const updated = latest.items.find((row) => row.id === id)
        if (updated) setActive(updated)
        setMessageOffset(
          Math.floor(Math.max(0, (updated?.revision ?? active.revision + 1) * 2 - 1) / 30) * 30,
        )
        setRevision((value) => value + 1)
      }
    } catch (cause) {
      if (!controller.signal.aborted && activeId.current === id) {
        setDraft('')
        setError(`${errorText(cause)}。可点击“重新加载会话”核对已保存消息后再决定是否重发。`)
      }
    } finally {
      if (!controller.signal.aborted && activeId.current === id) setSending(false)
    }
  }
  async function remove() {
    if (!active) return
    setBusy(true)
    setError('')
    try {
      await removeConversation(active.id)
      select(null)
      setRevision((value) => value + 1)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  return (
    <>
      <p className="muted">会话会保存问题与回答，可关联已保存的测评。</p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="conversation-layout">
        <aside className="card conversation-list">
          <h3>我的会话</h3>
          <button
            className="secondary"
            disabled={busy}
            onClick={() => setRevision((value) => value + 1)}
          >
            刷新会话列表
          </button>
          {busy && <p className="muted">正在读取…</p>}
          {!busy && !rows.length && <p className="muted">本页暂无会话</p>}
          <div className="thread-list">
            {rows.map((row) => (
              <button
                key={row.id}
                disabled={busy}
                className={active?.id === row.id ? 'thread active' : 'thread'}
                onClick={() => select(row)}
              >
                <strong>{row.title}</strong>
                <small>
                  {row.id.slice(0, 8)} · {row.assessment_id ? '已关联测评' : '普通知识问答'}
                </small>
              </button>
            ))}
          </div>
          <div className="pagination">
            <button
              className="secondary"
              disabled={busy || offset === 0}
              onClick={() => setOffset((value) => value - 20)}
            >
              上一页会话
            </button>
            <button
              className="secondary"
              disabled={busy || rows.length < 20}
              onClick={() => setOffset((value) => value + 20)}
            >
              下一页会话
            </button>
          </div>
          <hr />
          <h3>创建会话</h3>
          <form onSubmit={(event) => void create(event)}>
            <fieldset disabled={busy}>
              <label>
                会话标题
                <input
                  required
                  maxLength={80}
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                />
              </label>
              <label>
                关联已保存测评（选填）
                <select value={binding} onChange={(event) => setBinding(event.target.value)}>
                  <option value="">不关联测评</option>
                  {binding && !records.some((row) => row.id === binding) && (
                    <option value={binding}>已选择测评 {binding.slice(0, 8)}</option>
                  )}
                  {records.map((row) => (
                    <option key={row.id} value={row.id}>
                      {timeText(row.created_at)} · {row.id.slice(0, 8)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="pagination">
                <button
                  type="button"
                  className="secondary"
                  disabled={recordBusy || recordOffset === 0}
                  onClick={() => setRecordOffset((value) => value - 20)}
                >
                  上一页测评
                </button>
                <button
                  type="button"
                  className="secondary"
                  disabled={recordBusy || records.length < 20}
                  onClick={() => setRecordOffset((value) => value + 20)}
                >
                  下一页测评
                </button>
              </div>
              <p className="muted">创建后不能修改关联；需要更换时请创建另一会话。</p>
              <button disabled={busy || !title.trim()}>创建并打开会话</button>
            </fieldset>
          </form>
        </aside>
        <section className="card conversation-content">
          {!active ? (
            <div className="empty">
              <h2>选择或创建一个会话</h2>
              <p>历史消息和关联测评均属于当前账号。</p>
            </div>
          ) : (
            <>
              <div className="section-heading">
                <div>
                  <h2>{active.title}</h2>
                  <p className="muted">
                    {active.assessment_id
                      ? `关联测评 ${active.assessment_id.slice(0, 8)}`
                      : '未关联测评'}
                  </p>
                </div>
                <div className="row-actions">
                  <button
                    className="secondary"
                    disabled={sending || busy}
                    onClick={() => setRevision((value) => value + 1)}
                  >
                    重新加载会话
                  </button>
                  <button
                    className="secondary danger"
                    disabled={sending || busy}
                    onClick={() => setDeleting(true)}
                  >
                    删除当前会话…
                  </button>
                </div>
              </div>
              {deleting && (
                <div className="notice amber">
                  <p>将删除当前会话及全部消息，已保存测评仍保留。</p>
                  <div className="button-row">
                    <button
                      className="secondary"
                      disabled={busy}
                      onClick={() => setDeleting(false)}
                    >
                      取消删除
                    </button>
                    <button className="danger" disabled={busy} onClick={() => void remove()}>
                      确认删除会话
                    </button>
                  </div>
                </div>
              )}
              {loading ? (
                <p className="loading">正在读取消息…</p>
              ) : (
                <div className="messages" aria-live="polite">
                  {!messages.length ? (
                    <p className="empty">当前页没有消息，写下第一个问题吧。</p>
                  ) : (
                    messages.map((item) => (
                      <article key={item.id} className={`chat-message ${item.role}`}>
                        <span className="eyebrow">
                          {item.role === 'user'
                            ? '你的问题'
                            : item.content.status === 'demo_excerpt'
                              ? '助手 · 离线摘录'
                              : item.content.status === 'available'
                                ? '助手 · 引用式回答'
                                : '助手 · 状态说明'}
                        </span>
                        <p className="answer-text">
                          {item.content.text ?? item.content.answer ?? ''}
                        </p>
                        {item.content.evidence && <Sources sources={item.content.evidence} />}
                        {item.content.retrieval?.warnings.map((warning, index) => (
                          <p className="notice amber" key={index}>
                            {warning}
                          </p>
                        ))}
                        {item.role === 'assistant' && item.content.trace_id && (
                          <FeedbackBox traceId={item.content.trace_id} />
                        )}
                      </article>
                    ))
                  )}
                </div>
              )}
              <div className="pagination">
                <button
                  className="secondary"
                  disabled={loading || sending || messageOffset === 0}
                  onClick={() => setMessageOffset((value) => value - 30)}
                >
                  上一页消息
                </button>
                <span>消息第 {messageOffset / 30 + 1} 页</span>
                <button
                  className="secondary"
                  disabled={loading || sending || messages.length < 30}
                  onClick={() => setMessageOffset((value) => value + 30)}
                >
                  下一页消息
                </button>
              </div>
              <QAStreamView
                answer={clarification}
                draft={draft}
                progress={progress}
                busy={sending}
                onChoose={(id) => {
                  void send(undefined, id)
                }}
              />
              <form onSubmit={(event) => void send(event)}>
                <label>
                  本轮健康问题
                  <textarea
                    required
                    maxLength={500}
                    value={question}
                    disabled={sending || busy}
                    onChange={(event) => setQuestion(event.target.value)}
                    placeholder="例如：BMI应该如何填写？"
                  />
                </label>
                <p className="muted">
                  {question.length} / 500 · 提交后，问题和回答会保存到本会话。
                </p>
                <label className="checkbox">
                  <input
                    type="checkbox"
                    checked={useWeb}
                    disabled={sending}
                    onChange={(event) => setUseWeb(event.target.checked)}
                  />
                  补充检索权威网站资料（只发送规范概念与通用意图词）
                </label>
                {modelConsent.control}
                <button disabled={!question.trim() || sending || busy || loading}>
                  {sending ? '正在检索并保存本轮…' : '发送并保存本轮'}
                </button>
                {sending && (
                  <button
                    className="secondary"
                    type="button"
                    onClick={() => {
                      turn.current?.abort()
                      setSending(false)
                      setDraft('')
                      setError('已停止等待。请重新加载会话核对保存状态，再决定是否重发。')
                    }}
                  >
                    停止等待
                  </button>
                )}
              </form>
            </>
          )}
        </section>
      </div>
    </>
  )
}
