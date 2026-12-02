import { useModelConsent } from './components/ModelConsentControl'
import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { assess, getFields, getStatus, logout, request, saveAssessment } from './api'
import AuthPanel from './components/AuthPanel'
import Icon from './components/Icon'
import HealthArtwork from './components/HealthArtwork'
import ConversationPanel from './components/ConversationPanel'
import ExtractionPanel from './components/ExtractionPanel'
import { Sources } from './components/shared'
import HealthQuestionPanel from './components/HealthQuestionPanel'
import { useIdentity } from './useIdentity'
import type { Identity } from './useIdentity'
import type { Assessment, Field, Status } from './types'
import { pages, workspaceGroups, workspacePage } from './workspace'
import type { Page } from './workspace'

const DashboardPage = lazy(() => import('./DashboardPage'))
const HistoryPanel = lazy(() => import('./components/HistoryPanel'))
const KnowledgePanel = lazy(() => import('./components/KnowledgePanel'))
const AnalyticsPanel = lazy(() => import('./components/AnalyticsPanel'))
const BusinessDashboardPanel = lazy(() => import('./components/BusinessDashboardPanel'))
const GraphPanel = lazy(() => import('./components/GraphPanel'))
const TaskPanel = lazy(() => import('./components/TaskPanel'))
const OperationsPanel = lazy(() => import('./components/OperationsPanel'))
const EvaluationPanel = lazy(() => import('./components/EvaluationPanel'))
const PersonalFilesPanel = lazy(() => import('./components/PersonalFilesPanel'))
const MemoryPanel = lazy(() => import('./components/MemoryPanel'))
const AssistantPanel = lazy(() => import('./components/AssistantPanel'))
const meaning = (field: Field, value: string) =>
  field.options.find((option) => String(option.value) === value)?.label ?? value
const message = (cause: unknown) =>
  cause instanceof Error ? cause.message : '请求失败，请检查后端服务。'

function AssessmentPanel({
  fields,
  values,
  change,
  result,
  onResult,
  onAsk,
  onBusy,
  signedIn,
  onConversation,
}: {
  fields: Field[]
  values: Record<string, string>
  change: (name: string, value: string) => void
  result: Assessment | null
  onResult: (result: Assessment | null) => void
  onAsk: () => void
  onBusy: (value: boolean) => void
  signedIn: boolean
  onConversation: (id: string) => void
}) {
  const [question, setQuestion] = useState('')
  const [review, setReview] = useState<{
    features: Record<string, number>
    question: string
  } | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [save, setSave] = useState(false)
  const modelConsent = useModelConsent(JSON.stringify(review), true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const complete = fields.filter((field) => values[field.name]?.trim()).length
  const resultElement = useRef<HTMLElement>(null)
  useEffect(() => {
    if (result) resultElement.current?.scrollIntoView({ block: 'start' })
  }, [result])
  function prepare(event: React.FormEvent) {
    event.preventDefault()
    setError('')
    onResult(null)
    try {
      const features: Record<string, number> = {}
      for (const field of fields) {
        const raw = values[field.name]
        if (!raw?.trim()) throw new Error(`请填写${field.label}`)
        const value = Number(raw)
        if (
          !Number.isFinite(value) ||
          value < field.low ||
          value > field.high ||
          (field.integer && !Number.isInteger(value))
        )
          throw new Error(`请检查${field.label}的范围和格式`)
        features[field.name] = value
      }
      setReview({ features, question: question.trim() })
      setConfirmed(false)
      setSave(false)
    } catch (cause) {
      setError(message(cause))
    }
  }
  async function submit() {
    if (!review || !confirmed || busy) return
    setBusy(true)
    onBusy(true)
    setError('')
    try {
      const consent = modelConsent.take(false)
      onResult(
        await (save && signedIn
          ? saveAssessment(review.features, review.question, consent)
          : assess(review.features, review.question, undefined, consent)),
      )
      setReview(null)
    } catch (cause) {
      setError(message(cause))
    } finally {
      setBusy(false)
      onBusy(false)
    }
  }
  return (
    <>
      <div className="assessment-steps" aria-label="测评步骤">
        {['填写信息', '核对提交', '查看结果'].map((label, index) => (
          <div
            key={label}
            className={(result ? 2 : review ? 1 : 0) === index ? 'step current' : 'step'}
          >
            <span>{String(index + 1).padStart(2, '0')}</span>
            {label}
          </div>
        ))}
      </div>
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      {!review && !result ? (
        <form onSubmit={prepare} className="card assessment-form">
          <div className="section-heading">
            <div>
              <h3>填写健康信息</h3>
              <p className="muted">共 16 项，请按实际情况填写。</p>
            </div>
            <span className="badge">已填写 {complete} / 16</span>
          </div>
          <fieldset disabled={busy || !fields.length}>
            <legend className="sr-only">16项健康信息</legend>
            <div className="field-grid">
              {fields.map((field) => (
                <label key={field.name}>
                  {field.label}
                  {field.options.length ? (
                    <select
                      required
                      value={values[field.name] ?? ''}
                      onChange={(event) => change(field.name, event.target.value)}
                    >
                      <option value="">请选择</option>
                      {field.options.map((option) => (
                        <option key={option.value} value={option.value}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input
                      required
                      type="number"
                      min={field.low}
                      max={field.high}
                      step={field.integer ? 1 : 'any'}
                      value={values[field.name] ?? ''}
                      onChange={(event) => change(field.name, event.target.value)}
                    />
                  )}
                  {!field.options.length && (
                    <small>
                      {field.low}–{field.high}
                      {field.integer ? '，整数' : '，支持小数'}
                    </small>
                  )}
                </label>
              ))}
            </div>
            <details className="inline-help">
              <summary>问卷填写说明</summary>
              <p>年龄按分组选择，收入沿用原调查的美元家庭年收入分组。不了解的项目请先核实。</p>
            </details>
            <label className="question-field">
              希望进一步解释的问题（选填）
              <textarea
                maxLength={500}
                rows={3}
                value={question}
                onChange={(event) => {
                  setQuestion(event.target.value)
                  onResult(null)
                }}
                placeholder="例如：如何理解本次分数和问卷中的活动信息？"
              />
              <small>{question.length} / 500</small>
            </label>
          </fieldset>
          <div className="form-bottom">
            <p>保存与模型服务授权将在下一步单独确认。</p>
            <button disabled={!fields.length || busy}>下一步：核对信息</button>
          </div>
        </form>
      ) : review ? (
        <article className="card review-panel">
          <h2>提交前，再核对一次</h2>
          <p className="muted">以下是本次实际发送的信息。若含义不符，请返回修改。</p>
          <div className="review-grid">
            {fields.map((field) => (
              <div key={field.name}>
                <span>{field.label}</span>
                <strong>{meaning(field, String(review.features[field.name]))}</strong>
              </div>
            ))}
          </div>
          {review.question && <p>本次问题：{review.question}</p>}
          <label className="checkbox">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={busy}
              onChange={(event) => setConfirmed(event.target.checked)}
            />
            我已核对以上信息，确认提交本地测评
          </label>
          {modelConsent.control}
          {signedIn ? (
            <label className="checkbox">
              <input
                type="checkbox"
                checked={save}
                disabled={busy}
                onChange={(event) => setSave(event.target.checked)}
              />
              我同意将本次问卷与完整测评结果保存到我的账号
            </label>
          ) : (
            <p className="muted">当前为访客测评，不保存到个人历史。登录后可在提交前选择保存。</p>
          )}
          <div className="button-row">
            <button className="secondary" disabled={busy} onClick={() => setReview(null)}>
              返回修改
            </button>
            <button disabled={!confirmed || busy} onClick={() => void submit()}>
              {busy ? '正在测评并请求建议…' : '确认并提交测评'}
            </button>
          </div>
        </article>
      ) : null}
      {result && (
        <section ref={resultElement} className="card result" aria-live="polite">
          <div className="section-heading">
            <div>
              <h2>本次测评结果</h2>
              {result.record_id && (
                <p className="saved-notice">已保存至个人历史 · {result.record_id.slice(0, 8)}</p>
              )}
            </div>
            <button className="secondary" onClick={() => onResult(null)}>
              重新测评
            </button>
          </div>
          <div className="score-row">
            <strong className="score">{result.prediction.score.toFixed(4)}</strong>
            <div>
              <b>研究模型分数</b>
              <p>{result.prediction.notice}</p>
            </div>
          </div>
          <details className="inline-help">
            <summary>模型与问卷版本</summary>
            <p>
              {result.prediction.model_version} · {result.prediction.schema_version}
            </p>
          </details>
          <details className="details">
            <summary>查看本次16项问卷信息</summary>
            <div className="review-grid">
              {result.questionnaire.map((item) => (
                <div key={item.name}>
                  <span>{item.label}</span>
                  <strong>{item.meaning}</strong>
                </div>
              ))}
            </div>
          </details>
          <hr />
          <h3>健康教育建议</h3>
          {result.advice.status === 'available' && result.advice.content ? (
            <>
              <p>{result.advice.content.summary}</p>
              <h4>日常健康信息</h4>
              <ul>
                {result.advice.content.recommendations.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
              <h4>可与医生讨论的问题</h4>
              <ul>
                {result.advice.content.follow_up.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
              <Sources sources={result.advice.evidence} />
            </>
          ) : (
            <div className="notice amber">
              <strong>本次未生成大模型建议</strong>
              <p>{result.advice.message}</p>
            </div>
          )}
          {result.record_id && signedIn && (
            <button onClick={() => onConversation(result.record_id!)}>
              围绕已保存测评创建会话 →
            </button>
          )}
          <button className="secondary" onClick={onAsk}>
            使用本次已确认问卷继续提问 →
          </button>
        </section>
      )}
    </>
  )
}

function Workspace({ identity }: { identity: Identity }) {
  const role = identity.user!.role
  const admin = role === 'admin'
  const groups = workspaceGroups(role)
  const [requestedPage, setPage] = useState<Page>(admin ? 'knowledge' : 'assessment')
  const page = workspacePage(role, requestedPage)
  const group = groups.find((item) => item.pages.includes(page))!
  const [leaving, setLeaving] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const [fields, setFields] = useState<Field[]>([])
  const [status, setStatus] = useState<Status | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [values, setValues] = useState<Record<string, string>>({})
  const [result, setResult] = useState<Assessment | null>(null)
  const [last, setLast] = useState<Assessment | null>(null)
  const [useAssessment, setUseAssessment] = useState(false)
  const [busy, setBusy] = useState(false)
  const [conversationBinding, setConversationBinding] = useState<string | null>(null)
  const beginConversation = (id: string) => {
    setConversationBinding(id)
    setPage('conversations')
  }
  useEffect(() => {
    const controller = new AbortController()
    Promise.all([
      getFields(controller.signal),
      getStatus(controller.signal),
      request<{ status: string }>('/health', undefined, controller.signal),
    ])
      .then(([nextFields, nextStatus]) => {
        if (!controller.signal.aborted) {
          setFields(nextFields)
          setStatus(nextStatus)
          setError('')
        }
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(message(cause))
      })
    return () => controller.abort()
  }, [revision])
  useEffect(() => {
    window.scrollTo(0, 0)
  }, [page])
  const canReview = admin
  const canAnalyze = admin
  const current = pages.find((item) => item.id === page)!
  async function signOut() {
    setLeaving(true)
    setLogoutError('')
    try {
      await logout()
      identity.accept(null)
    } catch (cause) {
      setLogoutError(message(cause))
    } finally {
      setLeaving(false)
    }
  }
  return (
    <div className={admin ? 'layout admin-workspace' : 'layout personal-workspace'}>
      <aside className="sidebar">
        <a className="brand" href="/console">
          <span className="brand-mark">
            <Icon name="health" size={24} />
          </span>
          <span>
            {admin ? '健康管理后台' : '糖尿病健康助手'}
            <small>{admin ? '管理端' : '个人端'}</small>
          </span>
        </a>
        <span className="nav-caption">工作空间</span>
        <nav aria-label={admin ? '管理端主要功能' : '个人端主要功能'}>
          {groups.map((item) => (
            <button
              key={item.id}
              disabled={busy || leaving}
              className={group.id === item.id ? 'nav active' : 'nav'}
              aria-current={group.id === item.id ? 'page' : undefined}
              onClick={() => setPage(item.pages[0])}
            >
              <Icon name={item.id} />
              <span>{item.label}</span>
              {group.id === item.id && <span className="nav-indicator" />}
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom">
          {admin && (
            <a className="api-link" href="/docs" target="_blank" rel="noreferrer">
              <Icon name="records" size={16} />
              接口文档
              <Icon name="arrow" size={14} />
            </a>
          )}
          <button
            className="sidebar-profile"
            disabled={busy || leaving}
            onClick={() => setPage('account')}
          >
            <span className="avatar">{identity.user!.display_name.slice(0, 1).toUpperCase()}</span>
            <span>
              <strong>{identity.user!.display_name}</strong>
              <small>{admin ? '管理员' : '个人账号'}</small>
            </span>
            <Icon name="chevron" size={16} />
          </button>
        </div>
      </aside>
      <main>
        <header className="topbar">
          <div className="breadcrumbs">
            <span>{admin ? '管理工作台' : '我的健康'}</span>
            <Icon name="chevron" size={13} />
            <b>{group.label}</b>
          </div>
          <div className="topbar-actions">
            {admin && (
              <span className="connection-state">
                <i className={status ? 'online' : ''} />
                {status ? '服务已连接' : '连接中'}
              </span>
            )}
            <button
              className="logout-button secondary"
              disabled={busy || leaving}
              onClick={() => void signOut()}
            >
              <Icon name="logout" size={17} />
              {leaving ? '正在退出' : '退出登录'}
            </button>
          </div>
        </header>
        <div className="content" data-page={page}>
          {logoutError && (
            <p className="error" role="alert">
              {logoutError}
            </p>
          )}
          {identity.notice && (
            <p className="notice" role="status">
              {identity.notice}
            </p>
          )}
          <div className="page-heading">
            <h1>{page === 'account' ? (admin ? '管理账号' : '我的账号') : current.label}</h1>
            {page !== 'account' && <p>{current.subtitle}</p>}
          </div>
          {group.pages.length > 1 && (
            <nav className="workspace-tabs" aria-label={`${group.label}子功能`}>
              {group.pages.map((id) => (
                <button
                  key={id}
                  className={page === id ? '' : 'secondary'}
                  aria-current={page === id ? 'page' : undefined}
                  disabled={busy || leaving}
                  onClick={() => setPage(id)}
                >
                  {id === 'account' ? '账号信息' : pages.find((item) => item.id === id)!.label}
                </button>
              ))}
            </nav>
          )}
          {error && (
            <div className="error" role="alert">
              {error}{' '}
              <button className="text-button" onClick={() => setRevision((value) => value + 1)}>
                重新连接
              </button>
            </div>
          )}
          {status?.llm_mode === 'demo' && page !== 'dashboard' && (
            <div className="mode-note">当前为离线模式，问答展示资料原文。</div>
          )}
          {page === 'assessment' && (
            <AssessmentPanel
              fields={fields}
              values={values}
              change={(name, value) => {
                setValues((previous) => ({ ...previous, [name]: value }))
                setResult(null)
              }}
              result={result}
              onResult={(value) => {
                setResult(value)
                if (value) setLast(value)
              }}
              onAsk={() => {
                setUseAssessment(true)
                setPage('qa')
              }}
              onBusy={setBusy}
              signedIn={!!identity.user}
              onConversation={beginConversation}
            />
          )}
          {page === 'qa' && (
            <HealthQuestionPanel
              assessment={last}
              useAssessment={useAssessment}
              onUse={setUseAssessment}
            />
          )}
          {page === 'account' && <AuthPanel identity={identity} />}
          {page === 'memory' && identity.user && (
            <Suspense fallback={<p>加载个人记忆…</p>}>
              <MemoryPanel />
            </Suspense>
          )}
          {page === 'assistant' && identity.user && (
            <Suspense fallback={<p>加载健康助手…</p>}>
              <AssistantPanel />
            </Suspense>
          )}
          {page === 'files' && identity.user && (
            <Suspense fallback={<p>加载个人资料…</p>}>
              <PersonalFilesPanel userId={identity.user.id} />
            </Suspense>
          )}
          {page === 'history' && identity.user && (
            <Suspense fallback={<p className="loading">正在加载个人历史…</p>}>
              <HistoryPanel fields={fields} onConversation={beginConversation} />
            </Suspense>
          )}
          {page === 'conversations' && identity.user && (
            <ConversationPanel
              key={conversationBinding ?? 'unbound'}
              initialAssessment={conversationBinding}
            />
          )}
          {page === 'extraction' && identity.user && (
            <ExtractionPanel
              fields={fields}
              live={status?.llm_mode === 'live'}
              onApply={(candidate) => {
                setValues(
                  Object.fromEntries(
                    fields.map((field) => [
                      field.name,
                      candidate[field.name] == null ? '' : String(candidate[field.name]),
                    ]),
                  ),
                )
                setResult(null)
                setLast(null)
                setUseAssessment(false)
                setPage('assessment')
              }}
            />
          )}
          {page === 'dashboard' && (
            <Suspense fallback={<div className="loading">正在加载图表…</div>}>
              <DashboardPage />
            </Suspense>
          )}
          <Suspense fallback={<div className="loading">正在加载业务页面…</div>}>
            {page === 'knowledge' && canReview && (
              <div className="advanced-page card">
                <KnowledgePanel />
              </div>
            )}
            {page === 'analytics' && canAnalyze && (
              <div className="advanced-page card">
                <AnalyticsPanel />
              </div>
            )}
            {page === 'business' && canAnalyze && (
              <div className="advanced-page">
                <BusinessDashboardPanel />
              </div>
            )}
            {page === 'graph' && (
              <div className="advanced-page card">
                <GraphPanel canReview={canReview} />
              </div>
            )}
            {page === 'tasks' && canAnalyze && identity.user && (
              <div className="advanced-page card">
                <TaskPanel csrf={identity.user.csrf} />
              </div>
            )}
            {page === 'operations' && identity.user?.role === 'admin' && <OperationsPanel />}
            {page === 'evaluations' && admin && <EvaluationPanel onBusy={setBusy} />}
          </Suspense>
          {page === 'status' && (
            <section className="card">
              <div className="section-heading">
                <div>
                  <h2>服务运行情况</h2>
                  <p className="muted">状态只代表当前配置和本地加载情况。</p>
                </div>
                <button className="secondary" onClick={() => setRevision((value) => value + 1)}>
                  刷新状态
                </button>
              </div>
              <div className="status-grid">
                <article>
                  <span>后端接口</span>
                  <strong>{status ? '已连接' : '尚未连接'}</strong>
                </article>
                <article>
                  <span>本地分类器</span>
                  <strong>{status?.predictor_ready ? '已就绪' : '未就绪'}</strong>
                </article>
                <article>
                  <span>问卷字段</span>
                  <strong>{fields.length} 项</strong>
                </article>
                <article>
                  <span>大模型模式</span>
                  <strong>
                    {status?.llm_mode === 'live' ? '实时调用' : status ? '离线演示' : '未知'}
                  </strong>
                  <p>
                    {status?.llm_mode === 'live'
                      ? '配置为live不代表本次调用已经成功'
                      : '演示模式不会请求云端生成'}
                  </p>
                </article>
              </div>
            </section>
          )}
          {!admin && (
            <footer>
              <Icon name="shield" size={14} />
              健康信息仅供参考，不能替代医生诊断。
            </footer>
          )}
        </div>
      </main>
    </div>
  )
}

export default function App() {
  const identity = useIdentity()
  if (!identity.ready)
    return (
      <main className="session-loading">
        <section className="card">
          <h2>正在读取账号状态</h2>
          {identity.error ? (
            <>
              <p className="error" role="alert">
                {identity.error}
              </p>
              <button onClick={() => window.location.reload()}>重新连接</button>
            </>
          ) : (
            <p>正在恢复本机登录状态…</p>
          )}
        </section>
      </main>
    )
  if (!identity.user)
    return (
      <main className="auth-screen">
        <div className="auth-shell">
          <section className="auth-intro">
            <div className="brand">
              <span className="brand-mark">
                <Icon name="health" size={24} />
              </span>
              糖尿病健康助手
            </div>

            <h1>
              每一次记录，
              <br />
              都更了解自己。
            </h1>
            <p>你的测评、知识与健康记录，在这里连接。</p>
            <HealthArtwork />
            <div className="auth-features">
              <span>
                <Icon name="assessment" size={17} />
                健康测评
              </span>
              <span>
                <Icon name="assistant" size={17} />
                智慧问答
              </span>
              <span>
                <Icon name="analytics" size={17} />
                记录分析
              </span>
            </div>
          </section>
          <section className="auth-entry" aria-label="登录与注册">
            {identity.notice && (
              <p className="notice" role="status">
                {identity.notice}
              </p>
            )}
            <AuthPanel key={identity.revision} identity={identity} />
          </section>
          <p className="auth-footer">辅助测评与健康知识仅供参考，不能替代医生诊断。</p>
        </div>
      </main>
    )
  return <Workspace key={`${identity.revision}:${identity.user.role}`} identity={identity} />
}
