import { useEffect, useRef, useState } from 'react'
import { extractCandidate } from '../api'
import type { Candidate } from '../personalTypes'
import type { Field } from '../types'
import { errorText, fieldMeaning } from './shared'

export default function ExtractionPanel({
  fields,
  onApply,
  live,
}: {
  fields: Field[]
  onApply: (features: Record<string, number | null>) => void
  live: boolean
}) {
  const [text, setText] = useState('')
  const [consent, setConsent] = useState(false)
  const [candidate, setCandidate] = useState<Candidate | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!consent || !text.trim() || busy) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setCandidate(null)
    setError('')
    try {
      const value = await extractCandidate(text.trim(), controller.signal)
      if (!controller.signal.aborted) setCandidate(value)
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return (
    <section className="card">
      <h2>描述你的健康情况</h2>
      <p className="muted">只整理你明确提供的信息，不自动猜测否定病史，不自动提交测评。</p>
      {!live && (
        <div className="notice amber">
          当前为离线模式，模型抽取会返回不可用，你仍可直接到健康测评页手动填写。
        </div>
      )}
      <form onSubmit={(event) => void submit(event)}>
        <label>
          健康情况描述
          <textarea
            required
            maxLength={4000}
            rows={6}
            disabled={busy}
            value={text}
            onChange={(event) => {
              setText(event.target.value)
              setConsent(false)
              setCandidate(null)
            }}
            placeholder="例如：我47岁，BMI为23.75。只描述已经确认的信息，未知项可以不写。"
          />
        </label>
        <small>{text.length} / 4000</small>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={consent}
            disabled={busy}
            onChange={(event) => setConsent(event.target.checked)}
          />
          我同意将上述描述发送至配置的大模型服务，整理为待核对的候选字段
        </label>
        <button disabled={busy || !consent || !text.trim()}>
          {busy ? '正在整理候选信息…' : '提取候选字段'}
        </button>
      </form>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {candidate &&
        (candidate.status === 'unavailable' ? (
          <p className="notice amber" role="status">
            候选提取未完成：{candidate.message}。请改用手动填写。
          </p>
        ) : (
          <div className="candidate-result">
            <h3>候选问卷，尚未确认</h3>
            <p>{candidate.notice}</p>
            <p className="muted">
              待补充 {candidate.missing_fields.length} 项 · 冲突 {candidate.conflicts.length} 项
            </p>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>字段</th>
                    <th>候选含义</th>
                    <th>核对状态</th>
                  </tr>
                </thead>
                <tbody>
                  {fields.map((field) => {
                    const value = candidate.features[field.name]
                    const conflict = candidate.conflicts.includes(field.name)
                    return (
                      <tr key={field.name}>
                        <td>{field.label}</td>
                        <td>{value == null ? '留空，待你补充' : fieldMeaning(field, value)}</td>
                        <td>
                          {conflict ? '描述冲突，需核实' : value == null ? '未知' : '仍需本人确认'}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            <div className="notice amber">
              带回后会替换当前未提交问卷；未知和冲突项保持空白。请重新核对全部项目后再提交。
            </div>
            <button onClick={() => onApply(candidate.features)}>将候选带回问卷核对 →</button>
          </div>
        ))}
    </section>
  )
}
