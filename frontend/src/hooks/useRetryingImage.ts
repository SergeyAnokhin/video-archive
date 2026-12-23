import { useCallback, useEffect, useRef, useState } from 'react'

const BASE_DELAY_MS = 1500

/**
 * Preview source (`<img>` / `<video>`) that retries a few times, with growing
 * delay, when the load fails. A network source (SMB) answers a burst of preview
 * requests with a retryable 503 when it is saturated; without this a single
 * failure left the card empty until the folder was reopened. `failed` turns
 * true only once every retry has been used, so callers can fall back to
 * something else. Retries add a throwaway `_retry` query parameter so the
 * browser does not reuse the failed response.
 *
 * Given several URLs (the same picture in different formats, of which usually
 * one exists), each round tries them one right after another; `index` says
 * which one `src` is.
 */
export function useRetryingImage(urls: string | readonly string[], maxRetries = 2) {
  const list = typeof urls === 'string' ? [urls] : urls
  const key = list.join('\n')
  const count = list.length
  const [attempt, setAttempt] = useState(0)
  const [failed, setFailed] = useState(false)
  const timer = useRef<number | undefined>(undefined)

  useEffect(() => {
    window.clearTimeout(timer.current)
    setAttempt(0)
    setFailed(false)
  }, [key])

  useEffect(() => () => window.clearTimeout(timer.current), [])

  const round = Math.floor(attempt / count)
  const index = attempt % count

  const onError = useCallback(() => {
    if (index < count - 1) {
      setAttempt(attempt + 1)
      return
    }
    if (round >= maxRetries) {
      setFailed(true)
      return
    }
    const delay = BASE_DELAY_MS * 2 ** round + Math.random() * 500
    timer.current = window.setTimeout(() => setAttempt(attempt + 1), delay)
  }, [attempt, count, index, maxRetries, round])

  const url = list[index]
  const src = round === 0 ? url : `${url}${url.includes('?') ? '&' : '?'}_retry=${round}`
  return { src, index, onError, failed }
}
