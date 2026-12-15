import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { isTypingTarget, matchesHotkey } from '../utils/hotkeys'

// One persisted switch for how every picture/video fills its frame (user
// request): "default" keeps each place's own look -- grid thumbnails crop to
// fill (cover), viewers/players/the info card show the whole picture with
// black bars (contain) -- and "swapped" inverts all of them at once, so the
// grid shows whole frames and the viewers fill the screen, cropping the
// edges. Applied as `data-media-fit` on <html>, consumed by the
// `--fit-grid` / `--fit-view` custom properties in LibraryView.css.
interface MediaFitContextValue {
  swapped: boolean
  toggle: () => void
}

const MediaFitContext = createContext<MediaFitContextValue | null>(null)

const STORAGE_KEY = 'video-archive:media-fit-swapped'

function getInitialSwapped(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === 'true'
  } catch {
    return false
  }
}

export function MediaFitProvider({ children }: { children: ReactNode }) {
  const [swapped, setSwapped] = useState(getInitialSwapped)

  useEffect(() => {
    document.documentElement.dataset.mediaFit = swapped ? 'swapped' : 'default'
    try {
      window.localStorage.setItem(STORAGE_KEY, String(swapped))
    } catch {
      // Private browsing / quota exceeded -- session-only.
    }
  }, [swapped])

  // Document-wide on purpose: it must also work inside the player, the image
  // viewer and the info card, where other handlers own most keys.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || isTypingTarget(event.target) || !matchesHotkey(event, 'mediaFit')) {
        return
      }
      event.preventDefault()
      setSwapped((current) => !current)
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [])

  const value = useMemo(() => ({ swapped, toggle: () => setSwapped((current) => !current) }), [swapped])
  return <MediaFitContext.Provider value={value}>{children}</MediaFitContext.Provider>
}

export function useMediaFit(): MediaFitContextValue {
  const context = useContext(MediaFitContext)
  if (!context) {
    throw new Error('useMediaFit must be used within MediaFitProvider')
  }
  return context
}
