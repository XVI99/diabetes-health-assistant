import { useEffect, useRef, useState } from 'react'
import { request } from '../api'

interface Run {
  id: string
  state: string
  message: string
  events: { node: string; state: string; at: number }[]
  result: {
    rows?: { label?: string; value: number | null }[]
    notice?: string
  } | null
}
const terminal = new Set(['completed', 'failed', 'cancelled', 'interrupted'])

export default function TaskPanel({ csrf }: { csrf: string }) {
  const [run, setRun] = useState<Run | null>(null)
  const [transport, setTransport] = useState('sse')
  const [start, setStart] = useState('2026-10-01')
  const [end, setEnd] = useState('2026-10-07')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [observing, setObserving] = useState(false)
  const stop = useRef<() => void>(() => {})
  const socket = useRef<WebSocket | null>(null)
  const alive = useRef(true)
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
      stop.current()
    }
  }, [])

  function observe(identifier: string) {
    stop.current()
    setError('')
    setObserving(true)
    if (transport === 'sse') {
      const source = new EventSource(`/api/agent/runs/${identifier}/events`)
      stop.current = () => {
        source.close()
        if (alive.current) setObserving(false)
      }
      source.addEventListener('state', (event) => {
        const next = JSON.parse((event as MessageEvent<string>).data) as Run
        setRun(next)
        if (terminal.has(next.state)) stop.current()
      })
      source.addEventListener('pause', () => stop.current())
      source.onerror = () => {
        stop.current()
        if (alive.current) setError('观察连接已结束，可查询或继续观察原任务；不会自动重新提交。')
      }
    } else {
      const ws = new WebSocket(
        `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/agent/runs/${identifier}/ws`,
      )
      socket.current = ws
      stop.current = () => {
        ws.close()
        socket.current = null
        if (alive.current) setObserving(false)
      }
      ws.onopen = () => ws.send(JSON.stringify({ csrf }))
      ws.onmessage = (event) => {
        const value = JSON.parse(String(event.data)) as {
          type: string
          run?: Run
        }
        if (value.type === 'state' && value.run) {
          setRun(value.run)
          if (terminal.has(value.run.state)) stop.current()
        }
      }
      ws.onclose = (event) => {
        if (alive.current) {
          setObserving(false)
          if (event.code !== 1000) setError('连接已关闭，请检查会话或查询原任务状态。')
        }
      }
      ws.onerror = () => {
        if (alive.current) setError('实时连接失败，可查询原任务状态。')
      }
    }
  }
  async function action(callback: () => Promise<void>) {
    setBusy(true)
    setError('')
    try {
      await callback()
    } catch (cause) {
      if (alive.current) setError(cause instanceof Error ? cause.message : '操作失败')
    } finally {
      if (alive.current) setBusy(false)
    }
  }
  return (
    <section>
      <h2>任务管理</h2>
      <p>按渠道统计筛查人次，查看执行状态。当前使用合成演示数据。</p>
      <form
        onSubmit={(event) => {
          event.preventDefault()
          void action(async () => {
            const next = await request<Run>('/api/agent/runs', {
              kind: 'query',
              request: {
                question: '按渠道统计筛查人次',
                metric: 'screenings',
                group_by: 'channel',
                start,
                end,
              },
            })
            if (alive.current) {
              setRun(next)
              observe(next.id)
            }
          })
        }}
      >
        <label>
          开始日期
          <input required type="date" value={start} onChange={(e) => setStart(e.target.value)} />
        </label>
        <label>
          结束日期（含当天）
          <input required type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
        </label>
        <label>
          观察方式
          <select
            value={transport}
            disabled={observing}
            onChange={(e) => setTransport(e.target.value)}
          >
            <option value="sse">SSE单向推送</option>
            <option value="ws">WebSocket双向连接</option>
          </select>
        </label>
        <button disabled={busy || (!!run && !terminal.has(run.state))}>确认并创建一个任务</button>
      </form>
      {run && (
        <article>
          <p>任务：{run.id}</p>
          <p>
            状态：{run.state}；{run.message}
          </p>
          <p>观察连接：{observing ? '已连接' : '已结束'}</p>
          <button
            disabled={busy}
            onClick={() =>
              void action(async () => {
                setRun(await request<Run>(`/api/agent/runs/${run.id}`))
              })
            }
          >
            查询原任务状态
          </button>
          <button disabled={observing || terminal.has(run.state)} onClick={() => observe(run.id)}>
            继续观察原任务
          </button>
          <button
            disabled={busy || terminal.has(run.state)}
            onClick={() =>
              void action(async () => {
                if (socket.current?.readyState === WebSocket.OPEN)
                  socket.current.send(JSON.stringify({ action: 'cancel' }))
                else setRun(await request<Run>(`/api/agent/runs/${run.id}/cancel`, {}))
              })
            }
          >
            停止等待
          </button>
          <ol>
            {run.events.map((item, index) => (
              <li key={index}>
                {item.node}：{item.state}
              </li>
            ))}
          </ol>
          {run.result?.notice && <p>{run.result.notice}</p>}
          {run.result?.rows && (
            <table>
              <thead>
                <tr>
                  <th>分组</th>
                  <th>指标值</th>
                </tr>
              </thead>
              <tbody>
                {run.result.rows.map((row, index) => (
                  <tr key={index}>
                    <td>{row.label ?? '全部'}</td>
                    <td>{row.value ?? '缺失'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </article>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </section>
  )
}
