import { Check, Trash2, X } from 'lucide-react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { biggerResolution, biggerSize, recommendKeep, type DuplicatePair, type DuplicateSide, type Side } from '../utils/duplicates'
import { formatDuration, formatSize } from '../utils/format'
import { matchesHotkey, withHotkey } from '../utils/hotkeys'
import { TunePreviewCompare, type TuneTileData } from './TunePreviewCompare'
import './DuplicatesView.css'

interface DuplicateCompareModalProps {
  pair: DuplicatePair
  onClose: () => void
  onTrash: (fileId: string) => void
  onNotDuplicate: () => void
}

function videoTile(file: DuplicateSide, isOriginal: boolean, other: DuplicateSide): TuneTileData {
  return {
    key: file.id,
    title: file.file_name,
    src: `/api/files/${file.id}/stream`,
    offset: 0,
    state: 'ready',
    progress: null,
    message: null,
    sizeBytes: file.size_bytes,
    sizeIsEstimate: false,
    sizeRatio: !isOriginal && file.size_bytes && other.size_bytes ? file.size_bytes / other.size_bytes : null,
    encodeSeconds: null,
    workerName: null,
    isOriginal,
  }
}

/** Both copies side by side: two synced players (zoom/pan shared) for videos, two pictures for photos. */
export function DuplicateCompareModal({ pair, onClose, onTrash, onNotDuplicate }: DuplicateCompareModalProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const keep = recommendKeep(pair)
  const isVideo = pair.a.kind === 'video'
  const duration = Math.max(pair.a.duration_seconds ?? 0, pair.b.duration_seconds ?? 0) || 10

  function handleKeyDown(event: React.KeyboardEvent) {
    const native = event.nativeEvent
    if (matchesHotkey(native, 'trashLeft')) {
      event.preventDefault()
      onTrash(pair.a.id)
    } else if (matchesHotkey(native, 'trashRight')) {
      event.preventDefault()
      onTrash(pair.b.id)
    } else if (matchesHotkey(native, 'notDuplicate')) {
      event.preventDefault()
      onNotDuplicate()
    }
  }

  return createPortal(
    <div
      className="duplicates-compare-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={t('duplicates.compareTitle')}
      tabIndex={-1}
      ref={(element) => element?.focus()}
      onKeyDown={handleKeyDown}
    >
      <div className="duplicates-compare">
        <header className="duplicates-compare__header">
          <h3>
            {t('duplicates.compareTitle')} · {pair.exact ? t('duplicates.exact') : `${pair.similarity}%`}
          </h3>
          <button type="button" className="duplicates__icon-btn" aria-label={t('duplicates.close')} onClick={onClose}>
            <X size={18} />
          </button>
        </header>

        <div className="duplicates-compare__body">
          {isVideo ? (
            <TunePreviewCompare
              tiles={[videoTile(pair.a, true, pair.b), videoTile(pair.b, false, pair.a)]}
              duration={duration}
              maximized={false}
              onToggleMaximize={() => undefined}
            />
          ) : (
            <div className="duplicates-compare__images">
              {(['a', 'b'] as const).map((side) => (
                <figure key={side}>
                  <img src={`/api/files/${pair[side].id}/stream`} alt={pair[side].file_name} />
                </figure>
              ))}
            </div>
          )}
        </div>

        <div className="duplicates-compare__sides">
          {(['a', 'b'] as const).map((side) => (
            <CompareSide key={side} pair={pair} side={side} keep={keep === side} onTrash={() => onTrash(pair[side].id)} />
          ))}
        </div>

        <div className="duplicates-compare__actions">
          <button
            type="button"
            className="duplicates__small-btn"
            title={withHotkey(t('duplicates.notDuplicateHint'), 'notDuplicate')}
            onClick={onNotDuplicate}
          >
            <Check size={14} /> {t('duplicates.notDuplicate')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}

function CompareSide({ pair, side, keep, onTrash }: { pair: DuplicatePair; side: Side; keep: boolean; onTrash: () => void }) {
  const { t } = useTranslation()
  const file = pair[side]
  const na = t('library.mediaInfoUnavailable')
  return (
    <section className={`duplicates-compare__side${keep ? ' duplicates__card--keep' : ''}`}>
      <p className="duplicates__name" title={file.relative_path}>
        {keep && <span className="duplicates__badge duplicates__badge--keep">{t('duplicates.keep')}</span>} {file.relative_path}
      </p>
      <p className="duplicates-compare__facts">
        <span className={biggerSize(pair) === side ? 'duplicates__field--better' : ''}>
          {file.size_bytes !== null ? formatSize(file.size_bytes) : na}
        </span>
        {' · '}
        <span className={biggerResolution(pair) === side ? 'duplicates__field--better' : ''}>
          {file.width && file.height ? `${file.width}×${file.height}` : na}
        </span>
        {file.kind === 'video' && file.duration_seconds ? ` · ${formatDuration(file.duration_seconds)}` : ''}
      </p>
      <button
        type="button"
        className="duplicates__trash"
        onClick={onTrash}
        title={withHotkey(t('duplicates.trashHint'), side === 'a' ? 'trashLeft' : 'trashRight')}
      >
        <Trash2 size={14} /> {t('duplicates.trash')}
      </button>
    </section>
  )
}
