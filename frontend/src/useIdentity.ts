import { useCallback, useEffect, useRef, useState } from 'react'
import { currentUser, installSession } from './api'
import type { User } from './personalTypes'

export function useIdentity() {
  const [user, setUser] = useState<User | null>(null)
  const [ready, setReady] = useState(false)
  const [revision, setRevision] = useState(0)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const identity = useRef<User | null>(null)
  const generation = useRef(0)
  const channel = useRef<BroadcastChannel | null>(null)
  const accept = useCallback((next: User | null, broadcast = true) => {
    generation.current++
    const changed =
      identity.current?.id !== next?.id ||
      identity.current?.csrf !== next?.csrf ||
      identity.current?.role !== next?.role
    identity.current = next
    setUser(next)
    setReady(true)
    setError('')
    if (changed) {
      setNotice('')
      installSession(next?.csrf ?? '')
      setRevision((value) => value + 1)
    }
    if (broadcast) channel.current?.postMessage('identity-changed')
  }, [])
  const clearPrivate = useCallback((text: string) => {
    installSession(identity.current?.csrf ?? '')
    setRevision((value) => value + 1)
    setNotice(text)
    channel.current?.postMessage('identity-changed')
  }, [])
  useEffect(() => {
    let alive = true
    const controller = new AbortController()
    async function restore(clear = false) {
      const version = ++generation.current
      if (clear) {
        installSession('')
        identity.current = null
        setUser(null)
        setRevision((value) => value + 1)
        setReady(false)
      }
      try {
        const next = await currentUser(controller.signal)
        if (alive && version === generation.current) accept(next, false)
      } catch (cause) {
        if (alive && !controller.signal.aborted && version === generation.current) {
          setError(cause instanceof Error ? cause.message : '无法读取账号状态')
          setReady(false)
        }
      }
    }
    const expired = () => {
      accept(null, false)
      setNotice('登录已失效，页面中的个人信息已清空，请重新登录。')
    }
    const focused = () => {
      void restore()
    }
    window.addEventListener('identity-expired', expired)
    window.addEventListener('focus', focused)
    const bus =
      typeof BroadcastChannel !== 'undefined'
        ? new BroadcastChannel('diabetes-learn-identity')
        : null
    channel.current = bus
    if (bus)
      bus.onmessage = () => {
        void restore(true)
      }
    void restore()
    return () => {
      alive = false
      controller.abort()
      bus?.close()
      channel.current = null
      window.removeEventListener('identity-expired', expired)
      window.removeEventListener('focus', focused)
    }
  }, [accept])
  return { user, ready, revision, notice, error, accept, clearPrivate }
}
export type Identity = ReturnType<typeof useIdentity>
