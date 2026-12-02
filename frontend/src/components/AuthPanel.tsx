import { useState } from 'react'
import { currentUser, eraseData, login, logout, register, updateProfile } from '../api'
import type { Identity } from '../useIdentity'
import { errorText } from './shared'

export default function AuthPanel({ identity }: { identity: Identity }) {
  const { user, accept } = identity
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [name, setName] = useState(user?.display_name ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [erasing, setErasing] = useState(false)
  const [phrase, setPhrase] = useState('')
  async function authenticate(event: React.FormEvent) {
    event.preventDefault()
    if (mode === 'register' && password !== confirmation) {
      setError('两次输入的密码不一致，请重新确认。')
      return
    }
    setBusy(true)
    setError('')
    try {
      if (mode === 'register') await register(username, password)
      const next = await login(username, password)
      setPassword('')
      setConfirmation('')
      accept(next)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function profile(event: React.FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await updateProfile(name.trim())
      const next = await currentUser()
      if (next) {
        accept(next)
        setNotice('显示名称已更新。')
      }
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function signOut() {
    setBusy(true)
    setError('')
    try {
      await logout()
      accept(null)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  async function erase() {
    if (phrase !== '删除我的个人资料') return
    setBusy(true)
    setError('')
    try {
      const value = await eraseData()
      identity.clearPrivate(value.notice)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="account-layout">
      <section className="card">
        <h2>
          {user
            ? user.role === 'admin'
              ? '管理账号'
              : '我的账号'
            : mode === 'login'
              ? '欢迎回来'
              : '创建个人账号'}
        </h2>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="notice" role="status">
            {notice}
          </p>
        )}
        {!user ? (
          <>
            <div className="tabs">
              <button
                className={mode === 'login' ? '' : 'secondary'}
                disabled={busy}
                onClick={() => {
                  setMode('login')
                  setError('')
                  setPassword('')
                  setConfirmation('')
                }}
              >
                登录
              </button>
              <button
                className={mode === 'register' ? '' : 'secondary'}
                disabled={busy}
                onClick={() => {
                  setMode('register')
                  setError('')
                  setPassword('')
                  setConfirmation('')
                }}
              >
                注册
              </button>
            </div>
            <p className="auth-description">
              {mode === 'login' ? '登录，继续你的健康旅程。' : '创建账号，开始记录健康。'}
            </p>
            <form onSubmit={(event) => void authenticate(event)}>
              <fieldset disabled={busy}>
                <label>
                  用户名
                  <input
                    required
                    pattern="[a-zA-Z0-9_]{3,32}"
                    minLength={3}
                    maxLength={32}
                    placeholder="输入用户名"
                    autoComplete="username"
                    value={username}
                    onChange={(event) => setUsername(event.target.value)}
                  />
                  {mode === 'register' && <small>3–32 位字母、数字或下划线</small>}
                </label>
                <label>
                  密码
                  <input
                    required
                    type="password"
                    placeholder="输入密码"
                    minLength={12}
                    maxLength={128}
                    autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                  />
                  {mode === 'register' && <small>12–128 位</small>}
                </label>
                {mode === 'register' && (
                  <label>
                    确认密码
                    <input
                      required
                      type="password"
                      minLength={12}
                      maxLength={128}
                      autoComplete="new-password"
                      value={confirmation}
                      onChange={(event) => setConfirmation(event.target.value)}
                    />
                  </label>
                )}
              </fieldset>
              <button disabled={busy}>
                {busy ? '正在处理…' : mode === 'login' ? '登录账号' : '注册并登录'}
              </button>
            </form>
          </>
        ) : (
          <>
            <div className="account-profile">
              <span className="profile-avatar">{user.display_name.slice(0, 1).toUpperCase()}</span>
              <div>
                <strong>{user.username}</strong>
                <span className="muted">{user.role === 'admin' ? '管理员' : '个人账号'}</span>
              </div>
            </div>
            <form onSubmit={(event) => void profile(event)}>
              <label>
                显示名称
                <input
                  required
                  maxLength={60}
                  disabled={busy}
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              <div className="button-row">
                <button disabled={busy || !name.trim()}>保存名称</button>
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={() => void signOut()}
                >
                  退出登录
                </button>
              </div>
            </form>
            {user.role === 'user' && (
              <>
                <hr />
                <h3>清除我的个人资料</h3>
                <p className="muted">
                  删除本账号上传的个人文件、测评、会话和消息，并撤销文件授权。账号、访问审计、离线备份及模型服务商记录不在本次清除范围内。
                </p>
                {!erasing ? (
                  <button
                    className="danger secondary"
                    disabled={busy}
                    onClick={() => setErasing(true)}
                  >
                    清除个人数据…
                  </button>
                ) : (
                  <div className="notice amber">
                    <label>
                      输入“删除我的个人资料”以确认
                      <input
                        value={phrase}
                        disabled={busy}
                        onChange={(event) => setPhrase(event.target.value)}
                        autoComplete="off"
                      />
                    </label>
                    <div className="button-row">
                      <button
                        className="secondary"
                        disabled={busy}
                        onClick={() => {
                          setErasing(false)
                          setPhrase('')
                        }}
                      >
                        取消清除
                      </button>
                      <button
                        className="danger"
                        disabled={busy || phrase !== '删除我的个人资料'}
                        onClick={() => void erase()}
                      >
                        {busy ? '正在清除…' : '确认清除个人数据'}
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </>
        )}
      </section>
    </div>
  )
}
