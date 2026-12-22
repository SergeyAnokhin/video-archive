import { FileVideo, RotateCcw, Trash2, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, tryApi } from '../api/client'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { formatSize } from '../utils/format'
import { getRestoreConflict, TrashRestoreDialog, type RestoreConflict, type TrashRestoreItem } from './TrashRestoreDialog'
import './ConvertDialog.css'
import './TrashDialog.css'

type TrashItem = TrashRestoreItem

interface TrashResponse {
  items: TrashItem[]
  retention_days: number
}

const DAY_MS = 24 * 60 * 60 * 1000

interface TrashDialogProps {
  onClose: () => void
  /** A file went back to its folder: the open library listing may need a reload. */
  onRestored: () => void
}

/** What the source's trash holds (every deleted file lands there): thumbnails, restore, delete for good. */
export function TrashDialog({ onClose, onRestored }: TrashDialogProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  const [data, setData] = useState<TrashResponse | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [brokenPreviews, setBrokenPreviews] = useState<Set<string>>(new Set())
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null)
  // A restore that hit an existing file waits here for the user's choice (side-by-side comparison).
  const [conflict, setConflict] = useState<{ item: TrashItem; conflict: RestoreConflict } | null>(null)

  async function load() {
    const loaded = await tryApi<TrashResponse>('/api/trash')
    if (loaded) {
      setData(loaded)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  async function restore(item: TrashItem) {
    setBusyId(item.id)
    setMessage(null)
    try {
      await api(`/api/trash/${item.id}/restore`, { method: 'POST' })
      setMessage({ text: t('trash.restored') })
      onRestored()
    } catch (err) {
      const found = getRestoreConflict(err)
      if (found) {
        setConflict({ item, conflict: found })
      } else {
        const text = err instanceof ApiError || err instanceof Error ? err.message : String(err)
        setMessage({ text: t('trash.restoreFailed', { message: text }), error: true })
      }
    } finally {
      setBusyId(null)
      await load()
    }
  }

  async function eraseOne(item: TrashItem) {
    setBusyId(item.id)
    await tryApi(`/api/trash/${item.id}`, { method: 'DELETE' })
    setBusyId(null)
    await load()
  }

  async function emptyAll() {
    if (!window.confirm(t('trash.confirmEmpty'))) {
      return
    }
    await tryApi('/api/trash', { method: 'DELETE' })
    await load()
  }

  const items = data?.items ?? []
  const retentionDays = data?.retention_days ?? 30

  return (
    <div className="convert-dialog-overlay" onClick={onClose}>
      <div
        className="convert-dialog convert-dialog--wide"
        role="dialog"
        aria-modal="true"
        aria-label={t('trash.title')}
        onClick={(event) => event.stopPropagation()}
      >
        <h2 className="convert-dialog__title">{t('trash.title')}</h2>
        <p className="convert-dialog__hint">{t('trash.hint', { days: retentionDays })}</p>
        {data && items.length === 0 && <p className="convert-dialog__hint">{t('trash.empty')}</p>}

        <ul className="trash-dialog__list">
          {items.map((item) => {
            const daysLeft = Math.max(
              0,
              Math.ceil((new Date(item.trashed_at).getTime() + retentionDays * DAY_MS - Date.now()) / DAY_MS),
            )
            return (
              <li key={item.id} className="trash-dialog__row">
                <div className="trash-dialog__thumb">
                  {brokenPreviews.has(item.id) ? (
                    <FileVideo size={24} />
                  ) : (
                    <img
                      src={`/api/trash/${item.id}/preview`}
                      alt=""
                      loading="lazy"
                      onError={() => setBrokenPreviews((prev) => new Set(prev).add(item.id))}
                    />
                  )}
                </div>
                <div className="trash-dialog__info">
                  <span className="trash-dialog__path" title={item.original_relative_path}>
                    {item.original_relative_path}
                  </span>
                  {item.reason === 'converted' && (
                    <span className="convert-dialog__hint">
                      🔄 {t('trash.convertedOriginal', { name: (item.replaced_by_relative_path ?? '').split('/').pop() })}
                    </span>
                  )}
                  <span className="convert-dialog__hint">
                    {item.size_bytes !== null ? `${formatSize(item.size_bytes)} · ` : ''}
                    {new Date(item.trashed_at).toLocaleString()} · {t('trash.daysLeft', { count: daysLeft })}
                  </span>
                </div>
                <div className="trash-dialog__actions">
                  <button
                    type="button"
                    className="convert-dialog__button"
                    onClick={() => void restore(item)}
                    disabled={busyId === item.id}
                    aria-label={t('trash.restore')}
                    title={t('trash.restore')}
                  >
                    <RotateCcw size={14} />
                  </button>
                  <button
                    type="button"
                    className="convert-dialog__button"
                    onClick={() => void eraseOne(item)}
                    disabled={busyId === item.id}
                    aria-label={t('trash.deleteForever')}
                    title={t('trash.deleteForever')}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </li>
            )
          })}
        </ul>

        {message && (
          <p className={`convert-dialog__hint${message.error ? ' convert-dialog__hint--error' : ''}`}>
            {message.text}
          </p>
        )}

        <div className="convert-dialog__actions">
          {items.length > 0 && (
            <button type="button" className="convert-dialog__button" onClick={() => void emptyAll()}>
              <Trash2 size={14} /> {t('trash.emptyAll')}
            </button>
          )}
          <button type="button" className="convert-dialog__button" onClick={onClose}>
            <X size={14} /> {t('trash.close')}
          </button>
        </div>
      </div>
      {conflict && (
        <TrashRestoreDialog
          item={conflict.item}
          conflict={conflict.conflict}
          onCancel={() => setConflict(null)}
          onResolved={() => {
            setConflict(null)
            setMessage({ text: t('trash.restored') })
            onRestored()
            void load()
          }}
        />
      )}
    </div>
  )
}
