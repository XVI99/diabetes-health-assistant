import { useEffect, useState } from 'react'
import { request } from '../api'
import { errorText } from './shared'

interface Job {
  id: string
  status: string
  expires_at: number
  revoked_at: number | null
  error_code: string | null
}
interface Result {
  pages: { page: number; text: string }[]
  tables: { id: string; page: number; rows: (string | null)[][] }[]
  inspection: { warnings: { code: string; page?: number }[] }
}
const labels: Record<string, string> = {
  running: '正在识别',
  completed: '识别完成',
  failed: '识别失败',
  canceled: '已撤销',
  interrupted: '已中断，请重新授权',
  password_required: '需要PDF打开密码',
  password_invalid: 'PDF密码不正确',
  local_ocr_unavailable: '本地文字识别尚未就绪，请联系维护人员',
  encrypted_file_auth_failed: '加密文件验证失败，请联系维护人员核对',
  private_parse_failed: '处理未完成，请核对文件后重新授权',
}

export default function PrivatePDFPanel({ fileId }: { fileId: string }) {
  const [consent, setConsent] = useState(false)
  const [password, setPassword] = useState('')
  const [mode, setMode] = useState('auto')
  const [jobs, setJobs] = useState<Job[]>([])
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<Result | null>(null)
  const [resultJobId, setResultJobId] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const value = await request<{ items: Job[] }>(
          `/api/me/files/${fileId}/parses`,
          undefined,
          controller.signal,
        )
        if (controller.signal.aborted) return
        setJobs(value.items)
        if (value.items.some((j) => j.status === 'running' && j.expires_at > Date.now() / 1000))
          timer = setTimeout(() => void poll(), 2000)
      } catch (cause) {
        if (!controller.signal.aborted) setError(errorText(cause))
      }
    }
    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [fileId, revision])
  useEffect(() => {
    // Clear decrypted content as soon as its consent expires, including while idle.
    const timer = setInterval(() => {
      const job = jobs.find((j) => j.id === resultJobId)
      if (!job || job.expires_at <= Date.now() / 1000 || job.revoked_at) setResult(null)
    }, 1000)
    return () => clearInterval(timer)
  }, [jobs, resultJobId])
  async function act(operation: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await operation()
      setRevision((n) => n + 1)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="card">
      <h4>本人PDF的授权解析</h4>
      <p>
        在本地识别报告内容，不调用云端模型。结果加密保存，不会加入公共知识库。识别的文字、表格和数值需要对照原件确认。
      </p>
      <label>
        PDF打开密码（可留空）
        <input
          type="password"
          autoComplete="off"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      <label>
        识别方式
        <select value={mode} onChange={(e) => setMode(e.target.value)}>
          <option value="auto">自动识别</option>
          <option value="txt">只提取已有文字</option>
          <option value="ocr">重新识别页面图像</option>
        </select>
      </label>
      <label className="checkbox">
        <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
        我同意本次本地解析并加密保存识别结果，授权10分钟，可随时撤销。
      </label>
      <button
        disabled={busy || !consent}
        onClick={() =>
          void act(async () => {
            try {
              await request(`/api/me/files/${fileId}/parses`, {
                consent: true,
                expires_in_minutes: 10,
                pdf_password: password || null,
                ocr_mode: mode,
              })
            } finally {
              setPassword('')
              setConsent(false)
            }
            setResult(null)
          })
        }
      >
        授权并解析
      </button>
      {jobs.map((job) => (
        <p key={job.id}>
          {job.id.slice(0, 8)} · {labels[job.status] ?? job.status}
          {job.error_code ? ` · ${labels[job.error_code] ?? job.error_code}` : ''} · 截至
          {new Date(job.expires_at * 1000).toLocaleTimeString()}
          <button
            disabled={
              busy ||
              job.status !== 'completed' ||
              !!job.revoked_at ||
              job.expires_at <= Date.now() / 1000
            }
            onClick={() =>
              void act(async () => {
                const value = await request<Result>(
                  `/api/me/files/${fileId}/parses/${job.id}/result`,
                  {},
                  'POST',
                )
                if (job.expires_at > Date.now() / 1000) {
                  setResultJobId(job.id)
                  setResult(value)
                }
              })
            }
          >
            查看识别结果
          </button>
          <button
            disabled={busy || !!job.revoked_at}
            onClick={() =>
              void act(async () => {
                setResult(null)
                await request(`/api/me/files/${fileId}/parses/${job.id}`, undefined, 'DELETE')
              })
            }
          >
            撤销解析授权并删除产物
          </button>
        </p>
      ))}
      {result !== null && (
        <details open>
          <summary>仅本次页面显示的识别结果</summary>
          <button onClick={() => setResult(null)}>清除显示</button>
          {result.inspection.warnings.length > 0 && (
            <p className="notice amber">识别存在待核对事项，请重点检查文字遗漏、小数点和单位。</p>
          )}
          {result.pages.map((page) => (
            <section key={page.page}>
              <h4>第{page.page}页</h4>
              <p style={{ whiteSpace: 'pre-wrap' }}>
                {page.text || '未识别到文字，请对照原页检查。'}
              </p>
            </section>
          ))}
          {result.tables.map((table) => (
            <details key={table.id}>
              <summary>第{table.page}页表格（待核对）</summary>
              <div style={{ overflowX: 'auto' }}>
                <table>
                  <tbody>
                    {table.rows.map((row, i) => (
                      <tr key={i}>
                        {row.map((cell, j) => (
                          <td key={j}>{cell ?? '—'}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          ))}
        </details>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </section>
  )
}
