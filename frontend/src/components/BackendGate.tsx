import { useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../api/client'
import type { HealthResponse } from '../types/api'
import './BackendGate.css'

const RETRY_INTERVAL_MS = 1500
const PROBE_TIMEOUT_MS = 3000

/** Holds the app back until `/api/health` first answers. In dev the frontend
 * (vite) comes up in a second while the backend is still installing
 * requirements / initialising; without this gate every provider fetches once
 * on mount, fails, and the UI sits empty until a manual reload. Once the
 * backend has answered the children mount fresh (so they load their data
 * for the first time against a live backend) and the gate is never shown
 * again -- later outages are `BackendHealthWidget`'s job. */
export function BackendGate({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  const [ready, setReady] = useState(false)

  useEffect(() => {
    if (ready) return
    let cancelled = false
    let timer: number

    async function poll() {
      try {
        await api<HealthResponse>('/api/health', { timeoutMs: PROBE_TIMEOUT_MS })
        if (!cancelled) setReady(true)
      } catch {
        if (!cancelled) timer = window.setTimeout(() => void poll(), RETRY_INTERVAL_MS)
      }
    }

    void poll()
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [ready])

  if (ready) return <>{children}</>

  return (
    <div className="backend-gate" role="status" aria-live="polite">
      <span className="backend-gate__spinner" aria-hidden="true" />
      <p className="backend-gate__title">{t('backendGate.title')}</p>
      <p className="backend-gate__hint">{t('backendGate.hint')}</p>
    </div>
  )
}
