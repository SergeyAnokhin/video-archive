import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { isTypingTarget, matchesHotkey } from '../utils/hotkeys'

// Two independent persisted fit switches (user request): one for PREVIEWS
// (grid thumbnails, the info card, the image viewer/lightbox) and one for the
// full-screen video PLAYER. "fit" shows the whole frame with black bars
// (contain), "fill" fills the frame and crops the edges (cover). Applied as
// `data-media-fit` (previews) and `data-player-fit` (player) on <html>,
// consumed by the `--media-fit` / `--player-fit` custom properties in
// LibraryView.css. Key F (and the nav button) flips the switch of whichever
// side is active: the player while a PlaybackModal is mounted, previews
// otherwise.
interface MediaFitContextValue {
  /** Previews: true = cover, false = contain. */
  previewFill: boolean
  /** Full-screen video player: true = cover, false = contain. */
  playerFill: boolean
  /** True while a player is open, i.e. F/the button act on `playerFill`. */
  playerActive: boolean
  /** Flip the switch of the active side (player when open, else previews). */
  toggle: () => void
  /** Called by the player while mounted. */
  registerPlayer: () => () => void
}

const MediaFitContext = createContext<MediaFitContextValue | null>(null)

const PREVIEW_STORAGE_KEY = 'video-archive:media-fit-fill'
const PLAYER_STORAGE_KEY = 'video-archive:player-fit-fill'

function getInitial(key: string): boolean {
  try {
    return window.localStorage.getItem(key) === 'true'
  } catch {
    return false
  }
}

function persist(key: string, value: boolean) {
  try {
    window.localStorage.setItem(key, String(value))
  } catch {
    // Private browsing / quota exceeded -- session-only.
  }
}

export function MediaFitProvider({ children }: { children: ReactNode }) {
  const [previewFill, setPreviewFill] = useState(() => getInitial(PREVIEW_STORAGE_KEY))
  const [playerFill, setPlayerFill] = useState(() => getInitial(PLAYER_STORAGE_KEY))
  const [playerCount, setPlayerCount] = useState(0)
  const playerActive = playerCount > 0
  const registerPlayer = useCallback(() => {
    setPlayerCount((count) => count + 1)
    return () => setPlayerCount((count) => count - 1)
  }, [])

  useEffect(() => {
    document.documentElement.dataset.mediaFit = previewFill ? 'fill' : 'fit'
    persist(PREVIEW_STORAGE_KEY, previewFill)
  }, [previewFill])

  useEffect(() => {
    document.documentElement.dataset.playerFit = playerFill ? 'fill' : 'fit'
    persist(PLAYER_STORAGE_KEY, playerFill)
  }, [playerFill])

  // Document-wide on purpose: it must also work inside the player, the image
  // viewer and the info card, where other handlers own most keys.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || isTypingTarget(event.target) || !matchesHotkey(event, 'mediaFit')) {
        return
      }
      event.preventDefault()
      const setActive = playerActive ? setPlayerFill : setPreviewFill
      setActive((current) => !current)
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [playerActive])

  const value = useMemo<MediaFitContextValue>(
    () => ({
      previewFill,
      playerFill,
      playerActive,
      toggle: () => (playerActive ? setPlayerFill : setPreviewFill)((current) => !current),
      registerPlayer,
    }),
    [previewFill, playerFill, playerActive, registerPlayer],
  )
  return <MediaFitContext.Provider value={value}>{children}</MediaFitContext.Provider>
}

export function useMediaFit(): MediaFitContextValue {
  const context = useContext(MediaFitContext)
  if (!context) {
    throw new Error('useMediaFit must be used within MediaFitProvider')
  }
  return context
}

/** Mount in the full-screen player: while mounted, F acts on the player's fit. */
export function usePlayerFitScope() {
  const { registerPlayer } = useMediaFit()
  useEffect(() => registerPlayer(), [registerPlayer])
}
