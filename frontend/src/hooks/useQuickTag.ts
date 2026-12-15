import { useCallback, useEffect, useRef, useState } from 'react'
import { api, tryApi } from '../api/client'
import type { QuickTagState } from '../types/api'

const POLL_INTERVAL_MS = 2000

// One-tap AI tagging of a single file (`POST /api/files/{id}/quick-tag`): the
// run lives on the backend, so the viewer can close the tag popover, keep
// watching and come back later -- this hook just follows its state. It asks
// once when the file changes (a run may have finished while another file was
// on screen) and polls only while a run is in flight; `onFinished` fires when
// a run this component saw running ends, successfully or not.
export function useQuickTag(fileId: string, onFinished?: () => void) {
  const [state, setState] = useState<QuickTagState | null>(null)
  const [startError, setStartError] = useState<string | null>(null)
  const onFinishedRef = useRef(onFinished)
  onFinishedRef.current = onFinished
  const wasRunningRef = useRef(false)

  useEffect(() => {
    let cancelled = false
    setState(null)
    setStartError(null)
    wasRunningRef.current = false
    void tryApi<QuickTagState>(`/api/files/${fileId}/quick-tag`).then((data) => {
      if (!cancelled && data) {
        setState(data)
      }
    })
    return () => {
      cancelled = true
    }
  }, [fileId])

  const running = state?.status === 'running'

  useEffect(() => {
    if (running) {
      wasRunningRef.current = true
    } else if (wasRunningRef.current && state) {
      wasRunningRef.current = false
      onFinishedRef.current?.()
    }
  }, [running, state])

  useEffect(() => {
    if (!running) {
      return
    }
    let cancelled = false
    const timer = window.setInterval(() => {
      void tryApi<QuickTagState>(`/api/files/${fileId}/quick-tag`).then((data) => {
        if (!cancelled && data) {
          setState(data)
        }
      })
    }, POLL_INTERVAL_MS)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [fileId, running])

  // Resolves to false (and sets `startError`) when the run could not start.
  const start = useCallback(async () => {
    setStartError(null)
    try {
      setState(await api<QuickTagState>(`/api/files/${fileId}/quick-tag`, { method: 'POST' }))
      return true
    } catch (err) {
      setStartError(err instanceof Error ? err.message : String(err))
      return false
    }
  }, [fileId])

  // The viewer opened the popover: drop the "new tags" dot (locally at once,
  // then on the backend so it stays gone after a reload).
  const markSeen = useCallback(() => {
    setState((current) => (current && current.unseen ? { ...current, unseen: false } : current))
    void tryApi(`/api/files/${fileId}/quick-tag/seen`, { method: 'POST' })
  }, [fileId])

  return { state, startError, start, markSeen }
}
