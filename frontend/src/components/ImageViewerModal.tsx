import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronLeft, ChevronRight, Info, Trash2, X } from 'lucide-react'
import type { FileEntry } from '../types/api'
import { FolderQuickActions } from './FolderQuickActions'
import { QuickTagAdd } from './QuickTagAdd'
import { UserDefinedTagButton } from './UserDefinedTagButton'
import { isTypingTarget, matchesHotkey, modalCount, withHotkey } from '../utils/hotkeys'
import { hasEscapeHandlers } from '../hooks/useEscapeClose'
// The thumb-corner cluster (delete / info / tags / folders) is the player's own
// layout, reused as-is -- see PlaybackModal.css.
import './PlaybackModal.css'
import './ImageViewerModal.css'

interface ImageViewerModalProps {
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

export function ImageViewerModal({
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
}: ImageViewerModalProps) {
  const { t } = useTranslation()
  // Which of the two tag-add popovers is open, if any (user report: opening
  // one while the other was already open left both stacked on screen).
  const [openTagPicker, setOpenTagPicker] = useState<'quick' | 'user' | null>(null)

  // Re-registered on every render on purpose, see PlaybackModal.tsx.
  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (matchesHotkey(event, 'close')) {
        // An open tag popover is a sub-menu: Esc closes just that first.
        if (openTagPicker !== null) {
          setOpenTagPicker(null)
        } else if (!hasEscapeHandlers()) {
          // preventDefault: this listener runs first, and by the time the
          // library's own Esc handler (folder up) sees the same keypress the
          // viewer is already unmounted. LibraryView ignores a handled key.
          event.preventDefault()
          onClose()
        }
        return
      }
      if (isTypingTarget(event.target) || modalCount() > 1) {
        return
      }
      if (matchesHotkey(event, 'prev') && hasPrev && onPrev) {
        onPrev()
      } else if (matchesHotkey(event, 'next') && hasNext && onNext) {
        onNext()
      } else if (matchesHotkey(event, 'delete') && onDelete) {
        handleDelete()
      } else if (matchesHotkey(event, 'info') && onOpenInfo) {
        event.preventDefault()
        onOpenInfo()
      } else if (matchesHotkey(event, 'tags')) {
        // preventDefault: see PlaybackModal.tsx (the autofocused field would
        // otherwise receive the typed letter).
        event.preventDefault()
        setOpenTagPicker((current) => (current === 'quick' ? null : 'quick'))
      } else if (matchesHotkey(event, 'userTags')) {
        event.preventDefault()
        setOpenTagPicker((current) => (current === 'user' ? null : 'user'))
      }
    }
    // Capture phase, see the identical comment in PlaybackModal.tsx --
    // ImageViewerModal has no <video> to steal the key, but stays consistent
    // with it since both are wired the same way from LibraryView.
    document.addEventListener('keydown', handleKeyDown, true)
    return () => document.removeEventListener('keydown', handleKeyDown, true)
  })

  function handleDelete() {
    onDelete?.()
  }

  return (
    <div className="image-viewer-overlay" role="dialog" aria-modal="true" aria-label={file.file_name} onClick={onClose}>
      {/* Same bottom-right cluster as the player (user request); the player's
          +10 s / +1 min seek buttons become previous / next picture here. */}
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
              aria-label={t('imageViewerModal.info')}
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
          <div className="playback-overlay__seek">
            <button
              type="button"
              className="playback-overlay__seek-btn"
              aria-label={t('imageViewerModal.previous')}
              title={withHotkey(t('hint.prevItem'), 'prev')}
              disabled={!hasPrev || !onPrev}
              onClick={onPrev}
            >
              <ChevronLeft size={16} />
              {t('imageViewerModal.previousShort')}
            </button>
            <button
              type="button"
              className="playback-overlay__seek-btn"
              aria-label={t('imageViewerModal.next')}
              title={withHotkey(t('hint.nextItem'), 'next')}
              disabled={!hasNext || !onNext}
              onClick={onNext}
            >
              {t('imageViewerModal.nextShort')}
              <ChevronRight size={16} />
            </button>
          </div>
          <UserDefinedTagButton
            fileId={file.id}
            onTagAdded={onTagAdded}
            open={openTagPicker === 'user'}
            onOpenChange={(open) => setOpenTagPicker(open ? 'user' : null)}
          />
        </div>
        {onMoved && <FolderQuickActions fileId={file.id} onMoved={onMoved} placement="up" keyboard />}
      </div>

      <div className="image-viewer-overlay__top-right" onClick={(event) => event.stopPropagation()}>
        <button
          type="button"
          className="image-viewer-overlay__close"
          aria-label={t('imageViewerModal.close')}
          title={withHotkey(t('hint.close'), 'close')}
          onClick={onClose}
        >
          <X size={20} />
        </button>
      </div>

      {hasPrev && onPrev && (
        <div
          className="image-viewer-overlay__nav-zone image-viewer-overlay__nav-zone--prev"
          role="button"
          tabIndex={0}
          aria-label={t('imageViewerModal.previous')}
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
          <span className="image-viewer-overlay__nav" aria-hidden="true">
            <ChevronLeft size={24} />
          </span>
        </div>
      )}

      {hasNext && onNext && (
        <div
          className="image-viewer-overlay__nav-zone image-viewer-overlay__nav-zone--next"
          role="button"
          tabIndex={0}
          aria-label={t('imageViewerModal.next')}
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
          <span className="image-viewer-overlay__nav" aria-hidden="true">
            <ChevronRight size={24} />
          </span>
        </div>
      )}

      <img
        className="image-viewer-overlay__image"
        src={`/api/files/${file.id}/stream`}
        alt={file.file_name}
        onClick={(event) => event.stopPropagation()}
      />
    </div>
  )
}
