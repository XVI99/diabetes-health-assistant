import { EmptyState } from './shared'
import { useEffect, useRef, useState } from 'react'
import {
  downloadPersonalFile,
  grantPersonalFile,
  listFileGrants,
  listPersonalFiles,
  personalFileAudit,
  personalFileStatus,
  removePersonalFile,
  revokePersonalFile,
  uploadPersonalFile,
} from '../api'
import type { FileAccessEvent, FileGrant, PersonalFile } from '../privateFileTypes'
import { errorText } from './shared'
import PrivatePDFPanel from './PrivatePDFPanel'

const date = (value: number) => new Date(value * 1000).toLocaleString('zh-CN')

export default function PersonalFilesPanel({ userId }: { userId: string }) {
  const [files, setFiles] = useState<PersonalFile[]>([])
  const [status, setStatus] = useState<Awaited<ReturnType<typeof personalFileStatus>> | null>(null)
  const [offset, setOffset] = useState(0)
  const [revision, setRevision] = useState(0)
  const [file, setFile] = useState<File | null>(null)
  const [consent, setConsent] = useState(false)
  const [selected, setSelected] = useState('')
  const [grants, setGrants] = useState<FileGrant[]>([])
  const [audit, setAudit] = useState<FileAccessEvent[]>([])
  const [recipient, setRecipient] = useState('')
  const [minutes, setMinutes] = useState(10)
  const [grantConsent, setGrantConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const lifetime = useRef(new AbortController())
  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])
  useEffect(() => {
    const controller = new AbortController()
    void Promise.all([
      listPersonalFiles(offset, controller.signal),
      personalFileStatus(controller.signal),
    ])
      .then(([result, value]) => {
        if (!controller.signal.aborted) {
          setFiles(result.items)
          setStatus(value)
        }
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(errorText(cause))
      })
    return () => controller.abort()
  }, [offset, revision])
  useEffect(() => {
    const controller = new AbortController()
    setGrants([])
    setAudit([])
    setGrantConsent(false)
    if (selected)
      void Promise.all([
        listFileGrants(selected, controller.signal),
        personalFileAudit(selected, controller.signal),
      ])
        .then(([a, b]) => {
          if (!controller.signal.aborted) {
            setGrants(a.items)
            setAudit(b.items)
          }
        })
        .catch((cause: unknown) => {
          if (!controller.signal.aborted) setError(errorText(cause))
        })
    return () => controller.abort()
  }, [selected, revision])
  async function act(operation: () => Promise<void>) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await operation()
      if (!lifetime.current.signal.aborted) setRevision((value) => value + 1)
    } catch (cause: unknown) {
      if (!lifetime.current.signal.aborted) setError(errorText(cause))
    } finally {
      if (!lifetime.current.signal.aborted) setBusy(false)
    }
  }
  const extension = (type: string) =>
    ({ 'application/pdf': 'pdf', 'image/png': 'png', 'image/jpeg': 'jpg', 'text/plain': 'txt' })[
      type
    ] ?? 'bin'
  return (
    <section className="card">
      <h2>我的文件</h2>
      <p className="muted">
        加密保存病历与报告，仅本人或获授权账号可访问。不会加入公共知识库或发送到云端模型。
      </p>

      {status && !status.configured && (
        <p className="notice amber" role="status">
          文件服务暂不可用，请联系管理员。
        </p>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault()
          if (!file || !consent || file.size === 0 || file.size > 8 * 1024 * 1024) {
            setError('请选择1字节至8MiB的文件，并同意加密保存。')
            return
          }
          void act(async () => {
            await uploadPersonalFile(file)
            if (lifetime.current.signal.aborted) return
            setFile(null)
            setConsent(false)
            setNotice('文件已加密保存。原始文件名不会写入资料列表。')
            if (input.current) input.current.value = ''
          })
        }}
      >
        <label>
          上传文件（PDF、图片或文本，最大 8 MB）
          <input
            ref={input}
            type="file"
            accept=".pdf,.png,.jpg,.jpeg,.txt,.md"
            disabled={busy}
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
          />
        </label>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={consent}
            disabled={busy}
            onChange={(event) => setConsent(event.target.checked)}
          />
          我同意加密保存所选个人资料。
        </label>
        <button disabled={busy || !file || !consent || !status?.configured}>加密上传</button>
      </form>
      <h3>文件列表</h3>
      <p className="muted">下载后请自行保管明文副本；撤销授权只能阻止后续访问。</p>
      {!files.length && (
        <EmptyState title="还没有文件" description="上传后，在这里管理资料与访问授权。" />
      )}
      {files.map((row) => (
        <article className="card" key={row.id}>
          <strong>报告 {row.id.slice(0, 8)}</strong>
          <p>
            {date(row.created_at)} · {(row.size / 1024).toFixed(1)} KiB ·{' '}
            {row.owner_id === userId ? '本人资料' : '他人授权资料'}
          </p>
          <button
            disabled={busy}
            onClick={() => {
              void act(async () => {
                const blob = await downloadPersonalFile(row.id, lifetime.current.signal)
                if (lifetime.current.signal.aborted) return
                const url = URL.createObjectURL(blob)
                const link = document.createElement('a')
                link.href = url
                link.download = `report-${row.id}.${extension(row.media_type)}`
                link.click()
                window.setTimeout(() => URL.revokeObjectURL(url), 1000)
                setNotice('已发起明文下载。')
              })
            }}
          >
            解密下载
          </button>
          {row.owner_id === userId && (
            <>
              <button className="secondary" disabled={busy} onClick={() => setSelected(row.id)}>
                管理授权、解析与访问记录
              </button>
              <button
                className="secondary"
                disabled={busy}
                onClick={() => {
                  if (window.confirm('删除这份报告并撤销全部授权？此操作不能撤回已下载副本。'))
                    void act(async () => {
                      await removePersonalFile(row.id)
                      setSelected('')
                      setNotice('文件已删除，授权已关闭。')
                    })
                }}
              >
                删除
              </button>
            </>
          )}
        </article>
      ))}
      <button
        className="secondary"
        disabled={busy || offset === 0}
        onClick={() => {
          setSelected('')
          setOffset(Math.max(0, offset - 20))
        }}
      >
        上一页
      </button>
      <button
        className="secondary"
        disabled={busy || files.length < 20}
        onClick={() => {
          setSelected('')
          setOffset(offset + 20)
        }}
      >
        下一页
      </button>
      {selected && (
        <section className="card">
          <h3>报告 {selected.slice(0, 8)} 的授权</h3>
          {files.find((row) => row.id === selected)?.media_type === 'application/pdf' && (
            <PrivatePDFPanel key={selected} fileId={selected} />
          )}
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (!grantConsent) return
              void act(async () => {
                await grantPersonalFile(selected, recipient, minutes)
                setGrantConsent(false)
                setNotice('已授予指定账号限时下载权限。')
              })
            }}
          >
            <label>
              接收者账号
              <input
                required
                pattern="[a-zA-Z0-9_]{3,32}"
                value={recipient}
                disabled={busy}
                onChange={(event) => setRecipient(event.target.value)}
              />
            </label>
            <label>
              有效期（分钟）
              <input
                required
                type="number"
                min="1"
                max="10080"
                step="1"
                value={minutes}
                disabled={busy}
                onChange={(event) => setMinutes(Number(event.target.value))}
              />
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={grantConsent}
                disabled={busy}
                onChange={(event) => setGrantConsent(event.target.checked)}
              />
              我同意该账号在有效期内下载这份资料的明文副本。
            </label>
            <button disabled={busy || !grantConsent}>确认授权</button>
          </form>
          {grants.map((grant) => (
            <p key={grant.id}>
              接收者ID：{grant.recipient_id}；截至{date(grant.expires_at)}；
              {grant.revoked_at
                ? '已撤销'
                : grant.expires_at <= Date.now() / 1000
                  ? '已过期'
                  : '有效'}
              {!grant.revoked_at && (
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() => {
                    void act(async () => {
                      await revokePersonalFile(selected, grant.id)
                      setNotice('授权已撤销。')
                    })
                  }}
                >
                  撤销
                </button>
              )}
            </p>
          ))}
          <h3>最近访问记录</h3>
          {audit.map((event) => (
            <p key={event.id}>
              {date(event.created_at)} · {event.actor_id} · {event.action} · {event.outcome}
            </p>
          ))}
        </section>
      )}
    </section>
  )
}
