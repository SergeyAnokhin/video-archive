import { CalendarDays, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { api } from '../api/client'
import './ConvertDialog.css'

type SplitLevel = 'year' | 'month' | 'day'

interface SplitOption {
  levels: SplitLevel[]
  folder_count: number
  largest_group: number
}

interface DateSplitPreview {
  file_count: number
  dated_count: number
  undated_count: number
  from_name: number
  from_mtime: number
  min_date: string | null
  max_date: string | null
  options: SplitOption[]
}

interface SplitByDateDialogProps {
  path: string
  onClose: () => void
  onStarted: () => void
}

// The deepest-first default would be overkill for a handful of files: pick
// the coarsest option that leaves no folder above this many files.
const COMFORTABLE_FOLDER_SIZE = 100

export function SplitByDateDialog({ path, onClose, onStarted }: SplitByDateDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const [preview, setPreview] = useState<DateSplitPreview | null>(null)
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState(0)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    void (async () => {
      try {
        const query = new URLSearchParams({ path }).toString()
        const data = await api<DateSplitPreview>(`/api/directories/date-split-preview?${query}`)
        if (cancelled) return
        setPreview(data)
        const comfortable = data.options.findIndex((o) => o.largest_group <= COMFORTABLE_FOLDER_SIZE)
        setSelected(comfortable >= 0 ? comfortable : Math.max(0, data.options.length - 1))
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err))
      } finally {
        if (!cancelled) setLoading(false)
      }
    })()
    return () => {
      cancelled = true
    }
  }, [path])

  async function handleStart() {
    const option = preview?.options[selected]
    if (!option) return
    setStarting(true)
    setError(null)
    try {
      await api('/api/jobs/split-by-date', { method: 'POST', body: { path, levels: option.levels } })
      onStarted()
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setStarting(false)
    }
  }

  const levelsLabel = (levels: SplitLevel[]) =>
    levels.map((level) => t(`splitByDateDialog.level.${level}`)).join(' → ')

  return (
    <div className="convert-dialog-overlay" onClick={onClose}>
      <div
        className="convert-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('splitByDateDialog.title')}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{t('splitByDateDialog.title')}</h2>
        <p className="convert-dialog__hint">
          {t('splitByDateDialog.scopePath', { path: path || t('library.root') })}
        </p>

        {loading && <p className="convert-dialog__hint">{t('splitByDateDialog.checking')}</p>}

        {!loading && preview && (
          <>
            <p className="convert-dialog__hint">
              {t('splitByDateDialog.summary', {
                count: preview.file_count,
                from: preview.min_date ?? '—',
                to: preview.max_date ?? '—',
              })}
            </p>
            <p className="convert-dialog__hint">
              {t('splitByDateDialog.sources', { name: preview.from_name, mtime: preview.from_mtime })}
            </p>
            {preview.undated_count > 0 && (
              <p className="convert-dialog__hint">
                {t('splitByDateDialog.undated', { count: preview.undated_count })}
              </p>
            )}

            {preview.options.length === 0 ? (
              <p className="convert-dialog__hint">{t('splitByDateDialog.nothingToSplit')}</p>
            ) : (
              <fieldset className="convert-dialog__fieldset">
                <legend>{t('splitByDateDialog.choose')}</legend>
                {preview.options.map((option, index) => (
                  <label key={option.levels.join('/')} className="convert-dialog__radio">
                    <input
                      type="radio"
                      name="split-levels"
                      checked={selected === index}
                      onChange={() => setSelected(index)}
                    />
                    <span>
                      {levelsLabel(option.levels)}
                      <span className="convert-dialog__hint">
                        {' · '}
                        {t('splitByDateDialog.optionDetail', {
                          folders: option.folder_count,
                          largest: option.largest_group,
                        })}
                      </span>
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
            {preview.options.length > 0 && (
              <p className="convert-dialog__hint">{t('splitByDateDialog.note')}</p>
            )}
          </>
        )}

        {error && <p className="convert-dialog__hint convert-dialog__hint--error">{error}</p>}

        <div className="convert-dialog__actions">
          <button
            type="button"
            className="convert-dialog__button convert-dialog__button--primary"
            onClick={handleStart}
            disabled={loading || starting || !preview || preview.options.length === 0}
          >
            <CalendarDays size={14} /> {t('splitByDateDialog.run')}
          </button>
          <button type="button" className="convert-dialog__button" onClick={onClose}>
            <X size={14} /> {t('convertDialog.cancel')}
          </button>
        </div>
      </div>
    </div>
  )
}
