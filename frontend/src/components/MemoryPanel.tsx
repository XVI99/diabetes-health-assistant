import { EmptyState } from './shared'
import { useEffect, useState } from 'react'
import { forgetMemory, getMemories, proposeMemory, saveMemory } from '../api'
import type { MemoryKind, MemoryProfile } from '../assistantTypes'

export const memoryLabels: Record<MemoryKind, string> = {
  exercise: '运动偏好',
  diet: '饮食偏好',
  answer_style: '回答习惯',
  goal: '个人目标',
}
const errorText = (error: unknown) =>
  error instanceof Error ? error.message : '操作未完成，请刷新后重试。'

export default function MemoryPanel() {
  const [profile, setProfile] = useState<MemoryProfile | null>(null)
  const [kind, setKind] = useState<MemoryKind>('exercise')
  const [content, setContent] = useState('')
  const [days, setDays] = useState(90)
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    getMemories(controller.signal)
      .then(setProfile)
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
    return () => controller.abort()
  }, [])
  async function propose() {
    setBusy(true)
    setError('')
    setConsent(false)
    try {
      const result = await proposeMemory(content)
      setMessage(result.message)
      if (result.candidates[0]) {
        setKind(result.candidates[0].kind)
        setContent(result.candidates[0].content)
      }
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function save(event: React.FormEvent) {
    event.preventDefault()
    if (!profile || !consent || busy) return
    setBusy(true)
    setError('')
    try {
      setProfile(await saveMemory(kind, content.trim(), profile.revision, days))
      setConsent(false)
      setContent('')
      setMessage('已保存。只有选择使用偏好时，助手才会读取。')
    } catch (cause) {
      setError(errorText(cause))
      try {
        setProfile(await getMemories())
      } catch {
        // Keep the original error visible if refreshing also fails.
      }
    } finally {
      setBusy(false)
    }
  }
  async function forget(selected: MemoryKind) {
    if (!profile) return
    setBusy(true)
    setError('')
    try {
      setProfile(await forgetMemory(selected, profile.revision))
      setConsent(false)
      setMessage('已删除该记忆，并清除相关任务结果与派生回答。原始聊天可在个人会话中单独删除。')
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="card">
      <h2>偏好与目标</h2>
      <p className="muted">保存你确认的偏好，随时修改或删除。</p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {profile?.items.length === 0 && (
        <EmptyState
          icon="sparkle"
          title="还没有保存偏好"
          description="可以告诉助手你的饮食偏好或健康目标。"
        />
      )}
      {profile?.items.map((item) => (
        <article className="notice" key={item.id}>
          <strong>
            {memoryLabels[item.kind]} · 第 {item.version} 版
          </strong>
          <p>{item.content}</p>
          <p className="muted">有效至 {new Date(item.expires_at * 1000).toLocaleDateString()}</p>
          <button
            className="secondary"
            disabled={busy}
            onClick={() => {
              setKind(item.kind)
              setContent(item.content)
              setConsent(false)
            }}
          >
            修改
          </button>{' '}
          <button className="secondary" disabled={busy} onClick={() => void forget(item.kind)}>
            删除这项记忆
          </button>
        </article>
      ))}
      <form onSubmit={(event) => void save(event)}>
        <label>
          类型
          <select
            value={kind}
            onChange={(event) => {
              setKind(event.target.value as MemoryKind)
              setConsent(false)
            }}
          >
            {Object.entries(memoryLabels).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          希望记住的内容
          <textarea
            maxLength={240}
            minLength={2}
            required
            value={content}
            placeholder="例如：以后运动建议优先考虑步行，我不喜欢跑步。"
            onChange={(event) => {
              setContent(event.target.value)
              setConsent(false)
            }}
          />
        </label>
        <button
          className="secondary"
          type="button"
          disabled={busy || !content.trim()}
          onClick={() => void propose()}
        >
          本地识别候选类型
        </button>
        <label>
          有效天数
          <input
            type="number"
            min={1}
            max={365}
            required
            value={days}
            onChange={(event) => {
              setDays(Number(event.target.value))
              setConsent(false)
            }}
          />
        </label>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={consent}
            onChange={(event) => setConsent(event.target.checked)}
          />
          我已核对，并同意在本账号保存；同类偏好会替换旧版本
        </label>
        <button disabled={!profile || busy || !consent}>确认保存记忆</button>
      </form>
      <p className="muted">使用偏好生成云端回答时，仍需本次授权。</p>
    </section>
  )
}
