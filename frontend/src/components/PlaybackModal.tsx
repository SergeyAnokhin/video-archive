import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  ExternalLink,
  FastForward,
  Info,
  Link,
  PlayCircle,
  SkipForward,
  Trash2,
  X,
} from 'lucide-react'
import { api } from '../api/client'
import type { FileEntry, PlaybackInfo, PlaybackMode } from '../types/api'
import { FolderQuickActions } from './FolderQuickActions'
import { QuickTagAdd } from './QuickTagAdd'
import { UserDefinedTagButton } from './UserDefinedTagButton'
import { isCloseSwipe } from '../utils/swipeToClose'
import { isTypingTarget, matchesHotkey, modalCount, withHotkey } from '../utils/hotkeys'
import { hasEscapeHandlers } from '../hooks/useEscapeClose'
import { usePlayerFitScope } from '../context/MediaFitContext'
import './PlaybackModal.css'

// Native <video controls> bar height: a swipe starting this close to the
// bottom edge is the user scrubbing/adjusting, never a close gesture. Keep in
// sync with --playback-controls-clearance in PlaybackModal.css.
const CONTROLS_CLEARANCE_PX = 64
// Swipes that start on these are button/text interactions, not close gestures.
const SWIPE_IGNORE_SELECTOR =
  'button, a, input, code, .playback-overlay__direct-link, .playback-overlay__top-right, .playback-overlay__bottom-right'

interface PlaybackModalProps {
  file: FileEntry
  onClose: () => void
  onMoved?: () => void
  onOpenInfo?: () => void
  onDelete?: () => void
  onTagAdded?: () => void
  hasPrev?: boolean
  hasNext?: boolean
  onPrev?: () => void
  onNext?: () => void
}

export function PlaybackModal({
  file,
  onClose,
  onMoved,
  onOpenInfo,
  onDelete,
  onTagAdded,
  hasPrev,
  hasNext,
  onPrev,
  onNext,
}: PlaybackModalProps) {
  const { t } = useTranslation()
  // While the player is open, key F switches the player's fit, not the previews'.
  usePlayerFitScope()
  const [info, setInfo] = useState<PlaybackInfo | null>(null)
  const [mode, setMode] = useState<PlaybackMode | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  // Which of the two tag-add popovers is open, if any (user report: opening
  // one while the other was already open left both stacked on screen).
  const [openTagPicker, setOpenTagPicker] = useState<'quick' | 'user' | null>(null)
  const swipeStartRef = useRef<{ pointerId: number; x: number; y: number } | null>(null)
  const videoRef = useRef<HTMLVideoElement | null>(null)

  // Big forward-seek buttons (user request: the native scrub bar is hard to
  // hit precisely, so tapping +10 s / +1 min repeatedly is how you skim).
  function seekForward(seconds: number) {
    const video = videoRef.current
    if (video) {
      video.currentTime = video.currentTime + seconds
    }
  }

  useEffect(() => {
    let cancelled = false
    // Reset before fetching the new file's info (user report: prev/next
    // looked like it did nothing at all -- see the <video key={file.id}>
    // comment below for why leaving the previous file's `info` on screen
    // during this fetch is what actually broke it, not just a loading flash).
    setInfo(null)
    setMode(null)
    setError(null)
    void (async () => {
      try {
        const json = await api<PlaybackInfo>(`/api/files/${file.id}/playback`)
        if (!cancelled) {
          setInfo(json)
          setMode(json.mode)
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : String(err))
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [file.id])

  // Re-registered on every render on purpose: the shortcuts below call
  // handlers that close over fresh state (mode, open popover, file), and a
  // document listener is cheap to swap.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (matchesHotkey(event, 'close')) {
        // A dialog opened on top of the player (move-conflict) owns Esc.
        // An open tag popover is a sub-menu: Esc closes just that first.
        if (openTagPicker !== null) {
          setOpenTagPicker(null)
        } else if (!hasEscapeHandlers()) {
          // preventDefault: see ImageViewerModal.tsx -- keeps the library's
          // Esc (folder up) from also firing once the player has unmounted.
          event.preventDefault()
          onClose()
        }
        return
      }
      // Plain keys are typing while a tag field has focus; with a dialog open
      // on top of this screen (move-conflict) they belong to that dialog.
      if (isTypingTarget(event.target) || modalCount() > 1) {
        return
      }
      if (matchesHotkey(event, 'prev') && hasPrev && onPrev) {
        onPrev()
      } else if (matchesHotkey(event, 'next') && hasNext && onNext) {
        onNext()
      } else if (matchesHotkey(event, 'seek10') && mode === 'stream') {
        event.preventDefault()
        seekForward(10)
      } else if (matchesHotkey(event, 'seek60') && mode === 'stream') {
        event.preventDefault()
        seekForward(60)
      } else if (matchesHotkey(event, 'delete') && onDelete) {
        handleDelete()
      } else if (matchesHotkey(event, 'info') && onOpenInfo) {
        event.preventDefault()
        onOpenInfo()
      } else if (matchesHotkey(event, 'toggleMode') && info) {
        setMode((current) => (current === 'stream' ? 'direct_link' : 'stream'))
      } else if (matchesHotkey(event, 'tags')) {
        // preventDefault: the popover autofocuses its text field, and without it
        // the browser types this very keypress's letter into that field.
        event.preventDefault()
        setOpenTagPicker((current) => (current === 'quick' ? null : 'quick'))
      } else if (matchesHotkey(event, 'userTags')) {
        event.preventDefault()
        setOpenTagPicker((current) => (current === 'user' ? null : 'user'))
      }
    }
    // Capture phase (user report: arrow keys did nothing once the focused
    // native <video controls> element had already consumed ArrowLeft/Right
    // itself, for its own seek-by-a-few-seconds shortcut, before the event
    // reached a bubble-phase listener here) -- this way the app's own
    // prev/next always sees the key first, regardless of what the video
    // element does with it afterward.
    document.addEventListener('keydown', handleKeyDown, true)
    return () => document.removeEventListener('keydown', handleKeyDown, true)
  })

  async function handleCopyPath() {
    if (!info) {
      return
    }
    await navigator.clipboard.writeText(info.direct_path)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  function handleDelete() {
    onDelete?.()
  }

  function handlePointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    const startsOnControls = window.innerHeight - event.clientY < CONTROLS_CLEARANCE_PX
    const ignored = (event.target as HTMLElement).closest(SWIPE_IGNORE_SELECTOR) !== null
    if (!event.isPrimary || (event.pointerType === 'mouse' && event.button !== 0) || startsOnControls || ignored) {
      swipeStartRef.current = null
      return
    }
    swipeStartRef.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY }
  }

  function handlePointerUp(event: ReactPointerEvent<HTMLDivElement>) {
    const start = swipeStartRef.current
    swipeStartRef.current = null
    if (start && start.pointerId === event.pointerId && isCloseSwipe(event.clientX - start.x, event.clientY - start.y)) {
      onClose()
    }
  }

  return (
    <div
      className="playback-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={file.file_name}
      onClick={onClose}
      onPointerDown={handlePointerDown}
      onPointerUp={handlePointerUp}
      onPointerCancel={() => {
        swipeStartRef.current = null
      }}
    >
      <div className="playback-overlay__bottom-right" onClick={(event) => event.stopPropagation()}>
        {onDelete && (
          <button
            type="button"
            className="playback-overlay__delete"
            aria-label={t('library.deleteFile')}
            title={withHotkey(t('hint.deleteFile'), 'delete')}
            onClick={handleDelete}
          >
            <Trash2 size={16} />
          </button>
        )}
        <div className="playback-overlay__quick-actions">
          {onOpenInfo && (
            <button
              type="button"
              className="playback-overlay__info-toggle"
              aria-label={t('playbackModal.info')}
              title={withHotkey(t('hint.fileInfo'), 'info')}
              onClick={onOpenInfo}
            >
              <Info size={16} />
            </button>
          )}
          <QuickTagAdd
            fileId={file.id}
            onTagAdded={onTagAdded}
            open={openTagPicker === 'quick'}
            onOpenChange={(open) => setOpenTagPicker(open ? 'quick' : null)}
          />
        </div>
        <div className="playback-overlay__seek-row">
          {info && mode === 'stream' && (
            <div className="playback-overlay__seek">
              <button
                type="button"
                className="playback-overlay__seek-btn"
                aria-label={t('playbackModal.seekForward10')}
                title={withHotkey(t('hint.seek10'), 'seek10')}
                onClick={() => seekForward(10)}
              >
                <FastForward size={16} />
                {t('playbackModal.seekForward10Short')}
              </button>
              <button
                type="button"
                className="playback-overlay__seek-btn"
                aria-label={t('playbackModal.seekForward60')}
                title={withHotkey(t('hint.seek60'), 'seek60')}
                onClick={() => seekForward(60)}
              >
                <SkipForward size={16} />
                {t('playbackModal.seekForward60Short')}
              </button>
            </div>
          )}
          <UserDefinedTagButton
            fileId={file.id}
            onTagAdded={onTagAdded}
            open={openTagPicker === 'user'}
            onOpenChange={(open) => setOpenTagPicker(open ? 'user' : null)}
          />
        </div>
        {onMoved && <FolderQuickActions fileId={file.id} onMoved={onMoved} placement="up" keyboard />}
      </div>

      <div className="playback-overlay__top-right" onClick={(event) => event.stopPropagation()}>
        {info && (
          <button
            type="button"
            className="playback-overlay__mode-toggle"
            aria-label={mode === 'stream' ? t('playbackModal.switchToDirectLink') : t('playbackModal.switchToStream')}
            title={withHotkey(
              mode === 'stream' ? t('playbackModal.switchToDirectLink') : t('playbackModal.switchToStream'),
              'toggleMode',
            )}
            onClick={() => setMode(mode === 'stream' ? 'direct_link' : 'stream')}
          >
            {mode === 'stream' ? <Link size={14} /> : <PlayCircle size={14} />}
            <span className="playback-overlay__mode-toggle-label">
              {mode === 'stream' ? t('playbackModal.switchToDirectLink') : t('playbackModal.switchToStream')}
            </span>
          </button>
        )}
        <button
          type="button"
          className="playback-overlay__close"
          aria-label={t('playbackModal.close')}
          title={withHotkey(t('hint.close'), 'close')}
          onClick={onClose}
        >
          <X size={20} />
        </button>
      </div>

      {hasPrev && onPrev && (
        <div
          className="playback-overlay__nav-zone playback-overlay__nav-zone--prev"
          role="button"
          tabIndex={0}
          aria-label={t('playbackModal.previous')}
          title={withHotkey(t('hint.prevItem'), 'prev')}
          onClick={(event) => {
            event.stopPropagation()
            onPrev()
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault()
              onPrev()
            }
          }}
        >
          <span className="playback-overlay__nav" aria-hidden="true">
            <ChevronLeft size={24} />
          </span>
        </div>
      )}

      {hasNext && onNext && (
        <div
          className="playback-overlay__nav-zone playback-overlay__nav-zone--next"
          role="button"
          tabIndex={0}
          aria-label={t('playbackModal.next')}
          title={withHotkey(t('hint.nextItem'), 'next')}
          onClick={(event) => {
            event.stopPropagation()
            onNext()
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault()
              onNext()
            }
          }}
        >
          <span className="playback-overlay__nav" aria-hidden="true">
            <ChevronRight size={24} />
          </span>
        </div>
      )}

      {error && (
        <p className="playback-overlay__message playback-overlay__message--error">
          {t('playbackModal.loadError', { message: error })}
        </p>
      )}
      {!error && !info && <p className="playback-overlay__message">{t('playbackModal.loading')}</p>}

      {info && mode === 'stream' && (
        <video
          // Keyed by file id (user report: prev/next updated every bit of
          // app state -- the dialog's file, the nav buttons -- but the
          // actual playing video never changed). A <video><source src=.../>
          // element does NOT reload just because its <source> child's `src`
          // attribute changes on a re-render -- the browser only reads
          // <source> children once, when the element is first attached.
          // Without a `key` tied to the file, switching files left the
          // *original* video playing forever under the hood while
          // everything else silently moved on. The `key` forces React to
          // unmount/remount a fresh <video> per file, which does load its
          // <source> normally, same as a first-ever mount.
          key={file.id}
          ref={videoRef}
          className="playback-overlay__video"
          controls
          // No native fullscreen (user request): Chrome on Android otherwise
          // auto-enters fullscreen when the phone is rotated, which hides the
          // overlay buttons. This also removes the bar's fullscreen button.
          controlsList="nofullscreen"
          autoPlay
          // Plays over and over (user request) instead of stopping at the end.
          loop
          // Always start silent (user request); `muted` also keeps autoplay
          // allowed by browser policy. The user can unmute per video.
          muted
          onClick={(event) => event.stopPropagation()}
        >
          <source src={info.stream_url} />
          {t('playbackModal.streamNotSupported')}
        </video>
      )}

      {info && mode === 'direct_link' && (
        <div className="playback-overlay__direct-link" onClick={(event) => event.stopPropagation()}>
          <p className="playback-overlay__message">{t('playbackModal.directLinkHint')}</p>
          <code className="playback-overlay__path">{info.direct_path}</code>
          <button type="button" className="playback-overlay__copy-btn" onClick={() => void handleCopyPath()}>
            {copied ? <Check size={14} /> : <Copy size={14} />} {t('playbackModal.copyPath')}
          </button>
          {copied && <span className="playback-overlay__message">{t('playbackModal.copied')}</span>}

          <p className="playback-overlay__message">{t('playbackModal.rawStreamHint')}</p>
          <a
            className="playback-overlay__copy-btn"
            href={info.stream_url}
            target="_blank"
            rel="noopener noreferrer"
          >
            <ExternalLink size={14} /> {t('playbackModal.openRawStream')}
          </a>
        </div>
      )}
    </div>
  )
}
