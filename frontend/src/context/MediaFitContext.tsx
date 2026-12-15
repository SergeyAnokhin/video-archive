import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { isTypingTarget, matchesHotkey } from '../utils/hotkeys'

// One persisted switch for how every picture/video fills its frame (user
// request), the SAME everywhere -- grid thumbnails, the image viewer, the
// player and the info card: "fit" shows the whole frame with black bars
// (contain), "fill" fills the frame and crops the edges (cover). Applied as
// `data-media-fit` on <html>, consumed by the `--media-fit` custom property
// in LibraryView.css. Video grid previews are pre-rendered collages, so only
// the player is affected for videos.
interface MediaFitContextValue {
  fill: boolean
  toggle: () => void
}

const MediaFitContext = createContext<MediaFitContextValue | null>(null)

const STORAGE_KEY = 'video-archive:media-fit-fill'

function getInitialFill(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

export function MediaFitProvider({ children }: { children: ReactNode }) {
  const [fill, setFill] = useState(getInitialFill)

  useEffect(() => {
    document.documentElement.dataset.mediaFit = fill ? 'fill' : 'fit'
    try {
      window.localStorage.setItem(STORAGE_KEY, String(fill))
    } catch {
      // Private browsing / quota exceeded -- session-only.
    }
  }, [fill])

  // Document-wide on purpose: it must also work inside the player, the image
  // viewer and the info card, where other handlers own most keys.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || isTypingTarget(event.target) || !matchesHotkey(event, 'mediaFit')) {
        return
      }
      event.preventDefault()
      setFill((current) => !current)
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [])

  const value = useMemo(() => ({ fill, toggle: () => setFill((current) => !current) }), [fill])
  return <MediaFitContext.Provider value={value}>{children}</MediaFitContext.Provider>
}

export function useMediaFit(): MediaFitContextValue {
  const context = useContext(MediaFitContext)
  if (!context) {
    throw new Error('useMediaFit must be used within MediaFitProvider')
  }
  return context
}
