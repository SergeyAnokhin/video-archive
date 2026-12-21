import { useCallback, useEffect, useState } from 'react'
import { tryApi } from '../api/client'
import type { RemoteWorker } from '../types/api'

/** Where a conversion's ffmpeg runs: a remote worker when one is online (else
 * here), always here, or only on a worker. Mirrors the backend's
 * `ExecutionTarget`. */
export type ExecutionTarget = 'auto' | 'local' | 'remote'

const STORAGE_KEY = 'va.executionTarget'

function loadTarget(): ExecutionTarget {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored === 'auto' || stored === 'local' || stored === 'remote') return stored
  } catch {
    /* storage unavailable: fall through to the default */
  }
  return 'auto'
}

/** The chosen target (remembered between dialogs) and whether any remote
 * worker is enabled -- with none, the choice is moot and the UI hides it. */
export function useExecutionTarget() {
  const [target, setTargetState] = useState<ExecutionTarget>(loadTarget)
  const [hasWorkers, setHasWorkers] = useState(false)

  useEffect(() => {
    let cancelled = false
    void tryApi<RemoteWorker[]>('/api/remote-workers').then((workers) => {
      if (!cancelled) setHasWorkers(Array.isArray(workers) && workers.some((worker) => worker.enabled))
    })
    return () => {
      cancelled = true
    }
  }, [])

  const setTarget = useCallback((next: ExecutionTarget) => {
    setTargetState(next)
    try {
      localStorage.setItem(STORAGE_KEY, next)
    } catch {
      /* not remembered, still applied to this dialog */
    }
  }, [])

  // Sent with the job: when no worker is enabled the remembered "worker only"
  // would just fail every item, so it is not sent.
  const effective: ExecutionTarget = hasWorkers ? target : 'auto'
  return { target, setTarget, hasWorkers, effective }
}
