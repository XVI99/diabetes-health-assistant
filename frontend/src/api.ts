import type {
  PersonalAnalyticsCatalog,
  PersonalAnalysisPlan,
  PersonalAnalysisResult,
  PersonalClarification,
  PersonalPlanned,
} from './personalAnalyticsTypes'
import type {
  AssistantTask,
  AssistantPlanRequest,
  MemoryProfile,
  MemoryKind,
} from './assistantTypes'
import type { Answer, Assessment, Dashboard, Field, Status } from './types'
import type { PersonalFile, FileGrant, FileAccessEvent } from './privateFileTypes'
import type { BehaviorReview, BehaviorRun, BehaviorRunList, ReviewReceipt } from './behaviorReview'
import type {
  User,
  SavedAssessment,
  AssessmentRecord,
  Comparison,
  Conversation,
  ChatMessage,
  Candidate,
} from './personalTypes'

let csrf = ''
let sessionRevision = 0
export function installSession(token: string) {
  csrf = token
  sessionRevision++
}
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export async function request<T>(
  path: string,
  body?: unknown,
  signalOrMethod?: AbortSignal | string,
  method = body === undefined ? 'GET' : 'POST',
): Promise<T> {
  const signal = typeof signalOrMethod === 'string' ? undefined : signalOrMethod
  if (typeof signalOrMethod === 'string') method = signalOrMethod
  const revision = sessionRevision
  const privateRequest =
    (path.startsWith('/api/') &&
      ![
        '/api/assessment',
        '/api/assessment/schema',
        '/api/qa',
        '/api/dashboard',
        '/api/status',
        '/api/auth/login',
        '/api/auth/register',
      ].includes(path.split('?')[0])) ||
    path === '/api/auth/me' ||
    path === '/api/auth/logout'
  const write = !['GET', 'HEAD', 'OPTIONS'].includes(method)
  const response = await fetch(path, {
    method,
    credentials: 'same-origin',
    signal,
    headers: {
      ...(body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
      ...(write
        ? { 'X-Requested-With': 'diabetes-ui', ...(csrf ? { 'X-CSRF-Token': csrf } : {}) }
        : {}),
    },
    body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
  })
  if (privateRequest && revision !== sessionRevision)
    throw new DOMException('账号状态已变化，请重新操作', 'AbortError')
  if (response.status === 401 && privateRequest && csrf && typeof window !== 'undefined')
    window.dispatchEvent(new Event('identity-expired'))
  if (response.status === 204) return undefined as T
  let data: unknown
  try {
    data = await response.json()
  } catch {
    throw new Error('接口未返回JSON，请检查网页地址和后端服务。')
  }
  if (privateRequest && revision !== sessionRevision)
    throw new DOMException('账号状态已变化，请重新操作', 'AbortError')
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`
    if (data && typeof data === 'object') {
      if ('error' in data && typeof data.error === 'string') message = data.error
      else if ('detail' in data && Array.isArray(data.detail)) {
        message = (data.detail as { loc?: unknown[]; msg?: string }[])
          .map((item) => `${item.loc?.slice(1).join('.') ?? '输入'}：${item.msg ?? '不符合要求'}`)
          .join('；')
      }
    }
    throw new ApiError(message, response.status)
  }
  return data as T
}

export async function currentUser(signal?: AbortSignal) {
  try {
    return await request<User>('/api/auth/me', undefined, signal)
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null
    throw error
  }
}
export const register = (username: string, password: string) =>
  request<{ id: string; username: string }>('/api/auth/register', { username, password })
export const login = (username: string, password: string) =>
  request<User>('/api/auth/login', { username, password })
export const logout = () => request('/api/auth/logout', {})
export const updateProfile = (display_name: string) =>
  request('/api/auth/me', { display_name }, undefined, 'PATCH')
export const eraseData = () =>
  request<{ notice: string }>('/api/me/data', undefined, undefined, 'DELETE')

export const listBehaviorRuns = (signal?: AbortSignal) =>
  request<BehaviorRunList>('/api/admin/evaluations', undefined, signal)
export const getBehaviorRun = (id: string, signal?: AbortSignal) =>
  request<BehaviorRun>(`/api/admin/evaluations/${encodeURIComponent(id)}`, undefined, signal)
export const saveBehaviorReview = (
  id: string,
  revision: number,
  results: string,
  reviews: BehaviorReview[],
) =>
  request<ReviewReceipt>(
    `/api/admin/evaluations/${encodeURIComponent(id)}/review`,
    {
      expected_revision: revision,
      results_sha256: results,
      reviews: reviews.map(({ case_id, variant, result_sha256, checks, notes }) => ({
        case_id,
        variant,
        result_sha256,
        checks,
        notes: notes ?? '',
      })),
    },
    'PUT',
  )
export const submitBehaviorReview = (id: string, revision: number, results: string) =>
  request<ReviewReceipt>(`/api/admin/evaluations/${encodeURIComponent(id)}/submit`, {
    expected_revision: revision,
    results_sha256: results,
  })
export const submitAIBehaviorReview = (
  id: string,
  revision: number,
  results: string,
  aiReview: string,
) =>
  request<ReviewReceipt>(`/api/admin/evaluations/${encodeURIComponent(id)}/ai-review/submit`, {
    expected_revision: revision,
    results_sha256: results,
    ai_review_sha256: aiReview,
  })
export const exportBehaviorReview = (id: string) =>
  request<unknown>(`/api/admin/evaluations/${encodeURIComponent(id)}/export`)

export const personalFileStatus = (signal?: AbortSignal) =>
  request<{ configured: boolean; storage: string; public_bucket: string; private_bucket: string }>(
    '/api/me/files/status',
    undefined,
    signal,
  )
export const listPersonalFiles = (offset: number, signal?: AbortSignal) =>
  request<{ items: PersonalFile[] }>(`/api/me/files?limit=20&offset=${offset}`, undefined, signal)
export function uploadPersonalFile(file: File) {
  const body = new FormData()
  body.append('file', file)
  body.append('consent_to_store', 'true')
  return request<PersonalFile>('/api/me/files', body)
}
export const removePersonalFile = (id: string) =>
  request(`/api/me/files/${encodeURIComponent(id)}`, undefined, 'DELETE')
export const listFileGrants = (id: string, signal?: AbortSignal) =>
  request<{ items: FileGrant[] }>(
    `/api/me/files/${encodeURIComponent(id)}/grants`,
    undefined,
    signal,
  )
export const grantPersonalFile = (id: string, username: string, minutes: number) =>
  request<FileGrant>(`/api/me/files/${encodeURIComponent(id)}/grants`, {
    recipient_username: username,
    expires_in_minutes: minutes,
    purpose: 'view',
    consent: true,
  })
export const revokePersonalFile = (id: string, grant: string) =>
  request(
    `/api/me/files/${encodeURIComponent(id)}/grants/${encodeURIComponent(grant)}`,
    undefined,
    'DELETE',
  )
export const personalFileAudit = (id: string, signal?: AbortSignal) =>
  request<{ items: FileAccessEvent[] }>(
    `/api/me/files/${encodeURIComponent(id)}/audit`,
    undefined,
    signal,
  )

export async function downloadPersonalFile(id: string, signal?: AbortSignal): Promise<Blob> {
  const revision = sessionRevision
  const response = await fetch(`/api/me/files/${encodeURIComponent(id)}/content`, {
    method: 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    signal,
    headers: { 'X-Requested-With': 'diabetes-ui', 'X-CSRF-Token': csrf },
  })
  if (revision !== sessionRevision)
    throw new DOMException('账号状态已变化，请重新操作', 'AbortError')
  if (!response.ok) {
    if (response.status === 401 && typeof window !== 'undefined')
      window.dispatchEvent(new Event('identity-expired'))
    throw new ApiError('下载失败：授权可能已撤销、过期，或文件暂不可用。', response.status)
  }
  const blob = await response.blob()
  if (revision !== sessionRevision)
    throw new DOMException('账号状态已变化，请重新操作', 'AbortError')
  return blob
}
export const saveAssessment = (
  features: Record<string, number>,
  question: string,
  model_consent?: ModelConsent,
) =>
  request<SavedAssessment>('/api/me/assessments', {
    features,
    question,
    confirmed: true,
    consent_to_store: true,
    ...(model_consent ? { model_consent } : {}),
  })
export const listHistory = (offset = 0, signal?: AbortSignal) =>
  request<{ items: AssessmentRecord[] }>(
    `/api/me/assessments?limit=20&offset=${offset}`,
    undefined,
    signal,
  )
export const assessmentDetail = (id: string, signal?: AbortSignal) =>
  request<AssessmentRecord>(`/api/me/assessments/${encodeURIComponent(id)}`, undefined, signal)
export const removeAssessment = (id: string) =>
  request(`/api/me/assessments/${encodeURIComponent(id)}`, undefined, undefined, 'DELETE')
export const compareAssessments = (left: string, right: string, signal?: AbortSignal) =>
  request<Comparison>(
    `/api/me/assessments/compare?${new URLSearchParams({ left, right })}`,
    undefined,
    signal,
  )
export const listConversations = (offset = 0, signal?: AbortSignal) =>
  request<{ items: Conversation[] }>(
    `/api/me/conversations?limit=20&offset=${offset}`,
    undefined,
    signal,
  )
export const newConversation = (title: string, assessment_id: string | null) =>
  request<Conversation>('/api/me/conversations', { title, assessment_id })
export const removeConversation = (id: string) =>
  request(`/api/me/conversations/${encodeURIComponent(id)}`, undefined, undefined, 'DELETE')
export const listMessages = (id: string, offset = 0, signal?: AbortSignal) =>
  request<{ items: ChatMessage[] }>(
    `/api/me/conversations/${encodeURIComponent(id)}/messages?limit=30&offset=${offset}`,
    undefined,
    signal,
  )
export const sendTurn = (
  id: string,
  question: string,
  signal?: AbortSignal,
  model_consent?: ModelConsent,
) =>
  request<Answer>(
    `/api/me/conversations/${encodeURIComponent(id)}/messages`,
    { question, ...(model_consent ? { model_consent } : {}) },
    signal,
  )
export const extractCandidate = (text: string, signal?: AbortSignal) =>
  request<Candidate>('/api/me/extraction', { text, consent_to_send: true }, signal)
export async function getFields(signal?: AbortSignal) {
  const value = await request<{ fields: Field[] }>('/api/assessment/schema', undefined, signal)
  if (
    !Array.isArray(value.fields) ||
    value.fields.length !== 16 ||
    value.fields.some((field) => typeof field.low !== 'number' || typeof field.high !== 'number')
  )
    throw new Error('问卷接口与页面契约不一致，请检查后端版本。')
  return value.fields
}
export const getStatus = (signal?: AbortSignal) => request<Status>('/api/status', undefined, signal)
export const assess = (
  features: Record<string, number>,
  question: string,
  signal?: AbortSignal,
  model_consent?: ModelConsent,
) =>
  request<Assessment>(
    '/api/assessment',
    { features, confirmed: true, question, ...(model_consent ? { model_consent } : {}) },
    signal,
  )
export const ask = (
  question: string,
  features?: Record<string, number>,
  signal?: AbortSignal,
  model_consent?: ModelConsent,
) =>
  request<Answer>(
    '/api/qa',
    { question, ...(features ? { features } : {}), ...(model_consent ? { model_consent } : {}) },
    signal,
  )

export interface QAStreamEvent {
  event: string
  data: Record<string, unknown>
}

// POST事件流携带CSRF；不自动重试，以免重复调用模型或重复保存个人会话。
export async function streamOperation<T>(
  path: string,
  body: unknown,
  onEvent: (event: QAStreamEvent) => void,
  signal: AbortSignal,
  validateFinal: (value: Record<string, unknown>) => boolean,
): Promise<T> {
  const revision = sessionRevision
  const privateRequest = path.startsWith('/api/me/')
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    signal,
    headers: {
      'Content-Type': 'application/json',
      'X-Requested-With': 'diabetes-ui',
      ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
    },
    body: JSON.stringify(body),
  })
  const checkSession = () => {
    if (privateRequest && revision !== sessionRevision)
      throw new DOMException('账号状态已变化，请重新操作', 'AbortError')
  }
  checkSession()
  if (!response.ok) {
    if (response.status === 401 && privateRequest && typeof window !== 'undefined')
      window.dispatchEvent(new Event('identity-expired'))
    const error: unknown = await response.json().catch(() => null)
    const detail =
      error && typeof error === 'object' && 'error' in error && typeof error.error === 'string'
        ? error.error
        : `问答请求失败（HTTP ${response.status}）`
    throw new ApiError(detail, response.status)
  }
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream'))
    throw new Error('接口没有返回问答事件流')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let final: T | null = null
  try {
    while (!final) {
      const { value, done } = await reader.read()
      checkSession()
      if (done) break
      buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n')
      if (buffer.length > 256000) throw new Error('问答事件超过大小限制')
      let boundary: number
      while ((boundary = buffer.indexOf('\n\n')) >= 0) {
        const frame = buffer.slice(0, boundary)
        buffer = buffer.slice(boundary + 2)
        const event = frame
          .split('\n')
          .find((line) => line.startsWith('event:'))
          ?.slice(6)
          .trim()
        const raw = frame
          .split('\n')
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).trimStart())
          .join('\n')
        if (!event || !raw) continue
        const data: unknown = JSON.parse(raw)
        if (!data || typeof data !== 'object' || Array.isArray(data))
          throw new Error('问答事件格式不正确')
        onEvent({ event, data: data as Record<string, unknown> })
        if (event === 'error') throw new Error('本轮未完成，请重新加载个人会话核对保存状态')
        if (event === 'final') {
          if (!validateFinal(data as Record<string, unknown>)) throw new Error('最终回答契约不正确')
          final = data as T
          break
        }
      }
    }
    if (!final) throw new Error('问答连接在完成前中断，请核对会话后再决定是否重发')
    return final
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export function streamQuestion(
  path: string,
  body: {
    question: string
    use_web: boolean
    model_consent?: ModelConsent
    concept_id?: string
    features?: Record<string, number>
  },
  onEvent: (event: QAStreamEvent) => void,
  signal: AbortSignal,
): Promise<Answer> {
  return streamOperation<Answer>(
    path,
    body,
    onEvent,
    signal,
    (data) =>
      typeof data.status === 'string' &&
      typeof data.answer === 'string' &&
      Array.isArray(data.evidence),
  )
}
export async function getDashboard(start: string, end: string, signal?: AbortSignal) {
  const query = new URLSearchParams()
  if (start) query.set('start', start)
  if (end) query.set('end', end)
  const result = await request<Dashboard>(`/api/dashboard?${query}`, undefined, signal)
  if (!result.totals || typeof result.totals.marked !== 'number' || !Array.isArray(result.ages))
    throw new Error('大屏接口与页面契约不一致，请检查后端版本。')
  return result
}

export interface ModelConsent {
  accepted: boolean
  notice_id: string
  scopes: ('question' | 'history' | 'assessment' | 'memory' | 'analysis')[]
}
export interface ModelDisclosure {
  notice_id: string
  required: boolean
  recipients: { purpose: string; model: string; host: string }[]
  notice: string
}
export const getModelDisclosure = (signal?: AbortSignal) =>
  request<ModelDisclosure>('/api/qa/disclosure', undefined, signal)

export const getMemories = (signal?: AbortSignal) =>
  request<MemoryProfile>('/api/me/memories', undefined, signal)
export const proposeMemory = (text: string) =>
  request<{ candidates: { kind: MemoryKind; content: string }[]; message: string }>(
    '/api/me/memories/propose',
    { text },
  )
export const saveMemory = (
  kind: MemoryKind,
  content: string,
  expected_revision: number,
  expires_in_days: number,
) =>
  request<MemoryProfile>('/api/me/memories', {
    kind,
    content,
    expected_revision,
    expires_in_days,
    consent_to_store: true,
  })
export const forgetMemory = (kind: MemoryKind, expected_revision: number) =>
  request<MemoryProfile>(
    `/api/me/memories/${encodeURIComponent(kind)}`,
    { expected_revision },
    'DELETE',
  )
export const planAssistant = (body: AssistantPlanRequest) =>
  request<AssistantTask | { status: 'needs_clarification'; message: string }>(
    '/api/me/assistant/plan',
    body,
  )
export const listAssistantTasks = (signal?: AbortSignal) =>
  request<{ items: AssistantTask[] }>('/api/me/assistant/tasks', undefined, signal)
export const getAssistantTask = (id: string, signal?: AbortSignal) =>
  request<AssistantTask>(`/api/me/assistant/tasks/${encodeURIComponent(id)}`, undefined, signal)
export const cancelAssistantTask = (id: string, expected_revision: number) =>
  request<AssistantTask>(`/api/me/assistant/tasks/${encodeURIComponent(id)}/cancel`, {
    expected_revision,
  })
export function streamAssistantTask(
  id: string,
  expected_revision: number,
  model_consent: ModelConsent | undefined,
  onEvent: (event: QAStreamEvent) => void,
  signal: AbortSignal,
) {
  return streamOperation<AssistantTask>(
    `/api/me/assistant/tasks/${encodeURIComponent(id)}/stream`,
    { expected_revision, confirm_plan: true, ...(model_consent ? { model_consent } : {}) },
    onEvent,
    signal,
    (data) =>
      typeof data.id === 'string' &&
      typeof data.status === 'string' &&
      typeof data.revision === 'number',
  )
}

export const getPersonalAnalyticsCatalog = (signal?: AbortSignal) =>
  request<PersonalAnalyticsCatalog>('/api/me/analytics/catalog', undefined, signal)
export const planPersonalAnalysis = (question: string, signal?: AbortSignal) =>
  request<PersonalPlanned | PersonalClarification>('/api/me/analytics/plan', { question }, signal)
export const queryPersonalAnalysis = (plan: PersonalAnalysisPlan, signal?: AbortSignal) =>
  request<PersonalAnalysisResult | PersonalClarification>(
    '/api/me/analytics/query',
    { plan },
    signal,
  )
