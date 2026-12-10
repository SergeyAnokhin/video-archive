import { useCallback, useEffect, useRef, useState } from 'react'

const BASE_DELAY_MS = 1500

/**
 * `<img>` source that retries a few times, with growing delay, when the load
 * fails. A network source (SMB) answers a burst of preview requests with a
 * retryable 503 when it is saturated; without this a single failure left the
 * card empty until the folder was reopened. `failed` turns true only once
 * every retry has been used, so callers can fall back to something else.
 * Retries add a throwaway `_retry` query parameter so the browser does not
 * reuse the failed response.
 */
export function useRetryingImage(url: string, maxRetries = 2) {
  const [attempt, setAttempt] = useState(0)
  const [failed, setFailed] = useState(false)
  const timer = useRef<number | undefined>(undefined)

  useEffect(() => {
    window.clearTimeout(timer.current)
    setAttempt(0)
    setFailed(false)
  }, [url])

  useEffect(() => () => window.clearTimeout(timer.current), [])

  const onError = useCallback(() => {
    if (attempt >= maxRetries) {
      setFailed(true)
      return
    }
    const delay = BASE_DELAY_MS * 2 ** attempt + Math.random() * 500
    timer.current = window.setTimeout(() => setAttempt((current) => current + 1), delay)
  }, [attempt, maxRetries])

  const src = attempt === 0 ? url : `${url}${url.includes('?') ? '&' : '?'}_retry=${attempt}`
  return { src, onError, failed }
}
