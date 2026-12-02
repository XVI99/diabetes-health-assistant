import { useState } from 'react'
import { request } from '../api'

export default function FeedbackBox({ traceId }: { traceId: string }) {
  const [category, setCategory] = useState('unclear')
  const [comment, setComment] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  async function save() {
    setBusy(true)
    try {
      await request('/api/knowledge/feedback', {
        trace_id: traceId,
        category,
        comment,
      })
      setMessage('反馈已保存；它是待核对意见，不会自动当作正确答案。')
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : '保存失败')
    } finally {
      setBusy(false)
    }
  }
  return (
    <details>
      <summary>反馈这条回答</summary>
      <label>
        问题类型
        <select value={category} onChange={(e) => setCategory(e.target.value)}>
          <option value="unclear">解释不清楚</option>
          <option value="irrelevant">资料不相关</option>
          <option value="inaccurate">可能不准确</option>
          <option value="other">其他</option>
        </select>
      </label>
      <label>
        补充说明
        <textarea maxLength={500} value={comment} onChange={(e) => setComment(e.target.value)} />
      </label>
      <button disabled={busy} onClick={() => void save()}>
        保存反馈
      </button>
      <p role="status">{message}</p>
    </details>
  )
}
