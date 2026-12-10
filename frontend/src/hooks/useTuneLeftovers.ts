import { useCallback, useEffect, useState } from 'react'
import { tryApi } from '../api/client'
import type { TunePreviewLeftovers } from '../types/api'

const POLL_MS = 120_000

/** Tuning-preview clips that no open tuning window owns (left by a closed
 * tab, a crash or a backend restart). Re-checked on mount, every two minutes
 * and whenever a tuning window starts or finishes cleaning up
 * (`tune-previews-changed`). */
export function useTuneLeftovers(): { leftovers: TunePreviewLeftovers | null; refresh: () => Promise<void> } {
  const [leftovers, setLeftovers] = useState<TunePreviewLeftovers | null>(null)

  const refresh = useCallback(async () => {
    const result = await tryApi<TunePreviewLeftovers>('/api/tune-previews/leftovers')
    if (result) {
      setLeftovers(result)
    }
  }, [])

  useEffect(() => {
    void refresh()
    const timer = window.setInterval(() => void refresh(), POLL_MS)
    // The window's own DELETE may still be in flight when the event fires.
    const onChanged = () => window.setTimeout(() => void refresh(), 500)
    window.addEventListener('tune-previews-changed', onChanged)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('tune-previews-changed', onChanged)
    }
  }, [refresh])

  return { leftovers, refresh }
}
