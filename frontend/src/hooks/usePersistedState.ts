import { useCallback, useState } from 'react'

// useState that survives closing the window / reloading the page: the value is
// kept in this browser's localStorage under `key`. `sanitize` turns whatever
// was stored (possibly from an older version, or hand-edited) into a valid
// value, so a stale shape can never crash the caller.
export function usePersistedState<T>(
  key: string,
  fallback: T,
  sanitize: (raw: unknown) => T,
): [T, (next: T | ((current: T) => T)) => void] {
  const [value, setValue] = useState<T>(() => {
    try {
      const stored = window.localStorage.getItem(key)
      return stored === null ? fallback : sanitize(JSON.parse(stored))
    } catch {
      return fallback
    }
  })

  const update = useCallback(
    (next: T | ((current: T) => T)) => {
      setValue((current) => {
        const resolved = typeof next === 'function' ? (next as (current: T) => T)(current) : next
        try {
          window.localStorage.setItem(key, JSON.stringify(resolved))
        } catch {
          // Storage full or blocked: the filter still works, it just is not remembered.
        }
        return resolved
      })
    },
    [key],
  )

  return [value, update]
}
