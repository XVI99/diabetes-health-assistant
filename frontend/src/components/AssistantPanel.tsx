import { useEffect, useRef, useState } from 'react'
import {
  cancelAssistantTask,
  getAssistantTask,
  listAssistantTasks,
  listConversations,
  newConversation,
  planAssistant,
  streamAssistantTask,
} from '../api'
import type { AssistantTask } from '../assistantTypes'
import type { Conversation } from '../personalTypes'
import type { PersonalAnalysisPlan } from '../personalAnalyticsTypes'
import { EmptyState, Sources } from './shared'
import { useModelConsent } from './ModelConsentControl'

const toolLabels: Record<string, string> = {
  analyze_my_records: '查询并分析本人记录',
  recall_my_preferences: '读取已确认偏好',
  answer_with_evidence: '检索健康知识并生成有依据的回答',
}
const statusLabels: Record<string, string> = {
  planned: '等待核对计划',
  running: '执行中',
  waiting_consent: '等待本次外发授权',
  interrupted: '已暂停，可核对后继续',
  failed: '未完成，可重新尝试',
  completed: '已完成',
  invalidated: '资料已变化，需要重新规划',
  canceled: '已取消',
}
const errorText = (error: unknown) => (error instanceof Error ? error.message : '请求未完成。')
const day = (stamp: number) =>
  new Date(stamp).toLocaleDateString('en-CA', { timeZone: 'Asia/Shanghai' })

export default function AssistantPanel() {
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [conversationId, setConversationId] = useState('')
  const [question, setQuestion] = useState('')
  const [preferences, setPreferences] = useState(false)
  const [planner, setPlanner] = useState<'local' | 'model'>('local')
  const [tasks, setTasks] = useState<AssistantTask[]>([])
  const [task, setTask] = useState<AssistantTask | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [manual, setManual] = useState(false)
  const [start, setStart] = useState(day(Date.now() - 29 * 86400000))
  const [end, setEnd] = useState(day(Date.now()))
  const [metric, setMetric] = useState<PersonalAnalysisPlan['metric']>('score')
  const [action, setAction] = useState<PersonalAnalysisPlan['action']>('trend')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [draft, setDraft] = useState('')
  const [progress, setProgress] = useState<string[]>([])
  const running = useRef<AbortController | null>(null)
  const selectedConversation = conversations.find(
    (row) => row.id === (task?.conversation_id ?? conversationId),
  )
  const consent = useModelConsent(
    JSON.stringify([question, task?.id, task?.revision, preferences, planner]),
    !!selectedConversation?.assessment_id,
    !!selectedConversation?.revision,
    !!(task?.plan.use_preferences ?? preferences),
    !!task?.plan.analysis_plan,
  )
  useEffect(() => {
    const controller = new AbortController()
    Promise.all([listConversations(0, controller.signal), listAssistantTasks(controller.signal)])
      .then(([sessions, saved]) => {
        setConversations(sessions.items)
        setTasks(saved.items)
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
    return () => {
      controller.abort()
      running.current?.abort()
    }
  }, [])
  async function refresh(id?: string) {
    const [saved, sessions] = await Promise.all([listAssistantTasks(), listConversations(0)])
    setTasks(saved.items)
    setConversations(sessions.items)
    if (id) setTask(await getAssistantTask(id))
  }
  async function create() {
    setBusy(true)
    setError('')
    try {
      const value = await newConversation('健康助手', null)
      setConversations((rows) => [value, ...rows])
      setConversationId(value.id)
      setTask(null)
      setConfirmed(false)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function plan(event: React.FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setMessage('')
    setDraft('')
    setConfirmed(false)
    try {
      const value = await planAssistant({
        conversation_id: conversationId,
        question: question.trim(),
        use_preferences: preferences,
        planner,
        model_consent: consent.take(planner === 'model'),
        ...(manual
          ? {
              analysis_plan: {
                action,
                metric,
                start,
                end,
                group_by: 'day',
                explain: false,
                record_ids: [],
                limit: 20,
                offset: 0,
              },
            }
          : {}),
      })
      if ('id' in value) {
        setTask(value)
        await refresh()
      } else {
        setTask(null)
        setMessage(value.message)
      }
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function execute() {
    if (!task || !confirmed) return
    const id = task.id
    const controller = new AbortController()
    running.current = controller
    setBusy(true)
    setError('')
    setDraft('')
    setProgress([])
    try {
      const result = await streamAssistantTask(
        id,
        task.revision,
        consent.take(!!task.plan.knowledge),
        ({ event, data }) => {
          if (event === 'delta' && typeof data.text === 'string') {
            const delta = data.text
            setDraft((text) => text + delta)
          }
          if (event === 'reset') setDraft('')
          if (
            event === 'progress' &&
            typeof data.node === 'string' &&
            typeof data.status === 'string'
          ) {
            const label = toolLabels[data.node] ?? data.node
            const status = data.status
            setProgress((rows) => [...rows.slice(-29), `${label}：${status}`])
          }
        },
        controller.signal,
      )
      setTask(result)
      setConfirmed(false)
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause))
    } finally {
      setDraft('')
      setBusy(false)
      try {
        await refresh(id)
      } catch (cause) {
        setError(errorText(cause))
      }
    }
  }
  async function cancel() {
    if (!task) return
    running.current?.abort()
    setBusy(true)
    try {
      const latest = await getAssistantTask(task.id)
      setTask(await cancelAssistantTask(task.id, latest.revision))
      setConfirmed(false)
      setDraft('')
      await refresh(task.id)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="card assistant-panel">
      <h2>今天需要什么帮助？</h2>
      <p className="muted">查记录、看变化，也可以聊聊你的健康问题。</p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      <label>
        选择会话
        <select
          value={conversationId}
          disabled={busy}
          onChange={(event) => {
            setConversationId(event.target.value)
            setTask(null)
            setConfirmed(false)
          }}
        >
          <option value="">请选择会话</option>
          {conversations.map((row) => (
            <option value={row.id} key={row.id}>
              {row.title}
            </option>
          ))}
        </select>
      </label>
      <button className="secondary" disabled={busy} onClick={() => void create()}>
        新建会话
      </button>
      <form onSubmit={(event) => void plan(event)}>
        <label>
          你想了解什么
          <textarea
            required
            maxLength={500}
            value={question}
            disabled={busy}
            placeholder="比较我最近两次测评，再给我一些运动方面的知识建议。"
            onChange={(event) => {
              setQuestion(event.target.value)
              setTask(null)
              setConfirmed(false)
            }}
          />
        </label>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={preferences}
            disabled={busy}
            onChange={(event) => {
              setPreferences(event.target.checked)
              setTask(null)
              setConfirmed(false)
            }}
          />
          本次结合我已确认的偏好与目标
        </label>
        <label>
          问题理解方式
          <select
            value={planner}
            disabled={busy}
            onChange={(event) => {
              setPlanner(event.target.value as 'local' | 'model')
              setTask(null)
              setConfirmed(false)
            }}
          >
            <option value="local">本地解析</option>
            <option value="model">智能解析</option>
          </select>
        </label>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={manual}
            disabled={busy}
            onChange={(event) => {
              setManual(event.target.checked)
              setTask(null)
              setConfirmed(false)
            }}
          />
          手动指定个人记录查询条件
        </label>
        {manual && (
          <fieldset
            disabled={busy}
            onChange={() => {
              setTask(null)
              setConfirmed(false)
            }}
          >
            <legend>查询条件</legend>
            <label>
              开始日期
              <input
                type="date"
                value={start}
                onChange={(event) => setStart(event.target.value)}
                required
              />
            </label>
            <label>
              结束日期
              <input
                type="date"
                value={end}
                onChange={(event) => setEnd(event.target.value)}
                required
              />
            </label>
            <label>
              指标
              <select value={metric} onChange={(event) => setMetric(event.target.value)}>
                <option value="score">研究模型分数</option>
                <option value="BMI">BMI</option>
                <option value="count">测评次数</option>
                <option value="PhysActivity">活动选项</option>
              </select>
            </label>
            <label>
              方式
              <select
                value={action}
                onChange={(event) =>
                  setAction(event.target.value as PersonalAnalysisPlan['action'])
                }
              >
                <option value="trend">趋势</option>
                <option value="summary">统计</option>
                <option value="compare">范围内最近两次对比</option>
                <option value="records">记录列表</option>
              </select>
            </label>
          </fieldset>
        )}
        {consent.control}
        <button disabled={busy || !conversationId || !question.trim()}>生成计划</button>
      </form>
      {task && (
        <article className="notice">
          <h3>{statusLabels[task.status] ?? task.status}</h3>
          <p>{task.question}</p>
          <ol>
            {task.plan.tools?.map((tool) => (
              <li key={tool}>{toolLabels[tool] ?? tool}</li>
            ))}
          </ol>
          {task.plan.analysis_plan && (
            <p>
              记录范围：{task.plan.analysis_plan.start} 至 {task.plan.analysis_plan.end}；指标：
              {task.plan.analysis_plan.metric}；方式：{task.plan.analysis_plan.action}
            </p>
          )}
          {task.plan.planner_warning && <p>{task.plan.planner_warning}</p>}
          {task.result?.message && <p>{task.result.message}</p>}
          {['planned', 'waiting_consent', 'interrupted', 'failed'].includes(task.status) && (
            <>
              <label className="checkbox">
                <input
                  type="checkbox"
                  disabled={busy}
                  checked={confirmed}
                  onChange={(event) => setConfirmed(event.target.checked)}
                />
                我已核对本轮范围和步骤
              </label>
              <button disabled={busy || !confirmed} onClick={() => void execute()}>
                确认执行
              </button>
            </>
          )}
          {busy && (
            <button className="secondary" onClick={() => running.current?.abort()}>
              暂停本轮等待
            </button>
          )}{' '}
          {!['completed', 'canceled', 'invalidated'].includes(task.status) && (
            <button className="secondary" onClick={() => void cancel()}>
              取消任务
            </button>
          )}{' '}
          <button
            className="secondary"
            disabled={busy}
            onClick={() =>
              void refresh(task.id).catch((cause: unknown) => setError(errorText(cause)))
            }
          >
            刷新状态
          </button>
          {progress.map((line, index) => (
            <p key={index} className="muted">
              {line}
            </p>
          ))}
          {draft && (
            <div>
              <strong>生成草稿，尚未完成校验</strong>
              <p style={{ whiteSpace: 'pre-wrap' }}>{draft}</p>
            </div>
          )}
          {task.result?.answer && (
            <div>
              <p style={{ whiteSpace: 'pre-wrap' }}>{task.result.answer}</p>
              <Sources sources={task.result.evidence ?? []} />
            </div>
          )}
          {task.result?.personal_analysis?.summary && (
            <details>
              <summary>本地记录分析依据</summary>
              <p style={{ whiteSpace: 'pre-wrap' }}>{task.result.personal_analysis.summary}</p>
            </details>
          )}
        </article>
      )}
      <h3>最近任务</h3>
      {!tasks.length && (
        <EmptyState
          icon="assistant"
          title="还没有助手任务"
          description="写下问题，创建你的第一个计划。"
        />
      )}
      {tasks.map((row) => (
        <p key={row.id}>
          <button
            className="secondary"
            disabled={busy}
            onClick={() => {
              setTask(row)
              setConversationId(row.conversation_id)
              setQuestion(row.question)
              setConfirmed(false)
              setDraft('')
            }}
          >
            {statusLabels[row.status] ?? row.status} · {row.question || '资料已变化，内容已清除'}
          </button>
        </p>
      ))}
    </section>
  )
}
