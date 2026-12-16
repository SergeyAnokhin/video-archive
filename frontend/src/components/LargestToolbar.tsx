import { HardDrive, RefreshCcw, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { formatSize } from '../utils/format'
import { withHotkey } from '../utils/hotkeys'
import { LARGEST_KINDS, LARGEST_LIMITS, type LargestKind, type LargestMode } from '../utils/largestFiles'
import './LargestToolbar.css'
import './LibraryView.css'

interface LargestToolbarProps {
  mode: LargestMode
  /** Totals of the whole filtered set (not just the listed top N); null until loaded. */
  totals: { count: number; sizeBytes: number } | null
  onChange: (mode: LargestMode) => void
  onRefresh: () => void
  onClose: () => void
}

/** Replaces the folder toolbar while the library grid lists the largest files. */
export function LargestToolbar({ mode, totals, onChange, onRefresh, onClose }: LargestToolbarProps) {
  const { t } = useTranslation()
  return (
    <div className="library-view__toolbar largest-toolbar">
      <span className="largest-toolbar__title">
        <HardDrive size={16} /> {t('largest.title')}
      </span>
      <label className="largest-toolbar__field">
        {t('largest.type')}
        <select
          value={mode.kind}
          onChange={(event) => {
            onChange({ ...mode, kind: event.target.value as LargestKind })
            event.target.blur() // a focused <select> swallows the grid's keys (Esc, arrows, Del)
          }}
        >
          {LARGEST_KINDS.map((kind) => (
            <option key={kind} value={kind}>
              {t(`largest.kind.${kind}`)}
            </option>
          ))}
        </select>
      </label>
      <label className="largest-toolbar__field">
        {t('largest.top')}
        <select
          value={mode.limit}
          onChange={(event) => {
            onChange({ ...mode, limit: Number(event.target.value) })
            event.target.blur()
          }}
        >
          {LARGEST_LIMITS.map((limit) => (
            <option key={limit} value={limit}>
              {limit}
            </option>
          ))}
        </select>
      </label>
      {totals && (
        <span className="largest-toolbar__summary">
          {t('largest.summary', { count: totals.count, size: formatSize(totals.sizeBytes) })}
        </span>
      )}
      <button
        type="button"
        className="library-view__icon-btn largest-toolbar__refresh"
        aria-label={t('largest.refresh')}
        title={withHotkey(t('largest.refresh'), 'refresh')}
        onClick={onRefresh}
      >
        <RefreshCcw size={16} />
      </button>
      <button
        type="button"
        className="library-view__icon-btn"
        aria-label={t('largest.close')}
        title={withHotkey(t('largest.closeHint'), 'close')}
        onClick={onClose}
      >
        <X size={16} />
      </button>
    </div>
  )
}
