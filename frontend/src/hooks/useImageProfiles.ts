import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client'
import type { ImageProfile } from '../types/api'

/** The saved photo profiles (`GET /api/image-profiles`), loaded on mount. */
export function useImageProfiles() {
  const [profiles, setProfiles] = useState<ImageProfile[]>([])

  const refresh = useCallback(async () => {
    try {
      const data = await api<{ profiles: ImageProfile[] }>('/api/image-profiles')
      setProfiles(data.profiles)
    } catch {
      // Keep the last known list; the Settings section shows nothing worse than an empty one.
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  return { profiles, refresh }
}
