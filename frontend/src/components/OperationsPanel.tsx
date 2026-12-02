import { EmptyState } from './shared'
import { useState } from 'react'
import { request } from '../api'
interface Metrics {
  scope: string
  active_http: number
  http_total: number
  statuses: Record<string, number>
  http_mean_seconds: number
}
export default function OperationsPanel() {
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [ready, setReady] = useState<boolean | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function refresh() {
    setBusy(true)
    setError('')
    try {
      const [health, values] = await Promise.all([
        request<{ ready: boolean }>('/ready'),
        request<Metrics>('/api/ops/metrics'),
      ])
      setReady(health.ready)
      setMetrics(values)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '无法读取维护状态')
    } finally {
      setBusy(false)
    }
  }
  return (
    <section className="card">
      <div className="section-heading">
        <div>
          <h2>请求监测</h2>
          <p className="muted">统计自本次服务启动。</p>
        </div>
        <button disabled={busy} onClick={() => void refresh()}>
          {busy ? '正在检查…' : '刷新'}
        </button>
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!metrics && !busy && (
        <EmptyState
          icon="analytics"
          title="尚未读取监测数据"
          description="点击刷新，查看当前服务指标。"
        />
      )}
      {metrics && (
        <>
          <div className="metrics">
            <article className="metric">
              <span>本地分类器</span>
              <strong>{ready ? '已就绪' : '未就绪'}</strong>
            </article>
            <article className="metric">
              <span>累计请求</span>
              <strong>{metrics.http_total}</strong>
            </article>
            <article className="metric">
              <span>当前活动请求</span>
              <strong>{metrics.active_http}</strong>
            </article>
            <article className="metric">
              <span>平均耗时</span>
              <strong>{(metrics.http_mean_seconds * 1000).toFixed(0)} ms</strong>
            </article>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>响应状态</th>
                  <th>请求数</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(metrics.statuses).map(([status, count]) => (
                  <tr key={status}>
                    <td>{status}</td>
                    <td>{count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <p className="muted">就绪状态仅检查本地分类器，外部服务需单独检查。</p>
    </section>
  )
}
