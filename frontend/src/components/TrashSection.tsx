import { RotateCcw, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, tryApi } from '../api/client'
import { formatSize } from '../utils/format'

interface TrashItem {
  id: string
  original_relative_path: string
  file_name: string
  size_bytes: number | null
  is_video: boolean
  trashed_at: string
}

interface TrashResponse {
  items: TrashItem[]
  retention_days: number
}

const DAY_MS = 24 * 60 * 60 * 1000

/** Settings → Backup & Maintenance: what the source's trash holds (every deleted file lands there). */
export function TrashSection() {
  const { t } = useTranslation()
  const [data, setData] = useState<TrashResponse | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null)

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
      // The folder the file came back to may be open in the library.
      window.dispatchEvent(new Event('tune-previews-changed'))
    } catch (err) {
      const text = err instanceof ApiError || err instanceof Error ? err.message : String(err)
      setMessage({ text: t('trash.restoreFailed', { message: text }), error: true })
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
    <section className="settings-modal__section">
      <h3 className="settings-modal__section-title">{t('trash.title')}</h3>
      <p className="settings-modal__hint">{t('trash.hint', { days: retentionDays })}</p>
      {data && items.length === 0 && <p className="settings-modal__hint">{t('trash.empty')}</p>}

      {items.map((item) => {
        const daysLeft = Math.max(
          0,
          Math.ceil((new Date(item.trashed_at).getTime() + retentionDays * DAY_MS - Date.now()) / DAY_MS),
        )
        return (
          <div key={item.id} className="backup-row">
            <div>
              <span className="settings-modal__field-label" title={item.original_relative_path}>
                {item.original_relative_path}
              </span>
              <p className="settings-modal__hint">
                {item.size_bytes !== null ? `${formatSize(item.size_bytes)} · ` : ''}
                {new Date(item.trashed_at).toLocaleString()} · {t('trash.daysLeft', { count: daysLeft })}
              </p>
            </div>
            <div className="settings-modal__actions">
              <button
                type="button"
                className="settings-modal__option settings-modal__option--icon"
                onClick={() => void restore(item)}
                disabled={busyId === item.id}
                aria-label={t('trash.restore')}
                title={t('trash.restore')}
              >
                <RotateCcw size={14} />
              </button>
              <button
                type="button"
                className="settings-modal__option settings-modal__option--icon"
                onClick={() => void eraseOne(item)}
                disabled={busyId === item.id}
                aria-label={t('trash.deleteForever')}
                title={t('trash.deleteForever')}
              >
                <Trash2 size={14} />
              </button>
            </div>
          </div>
        )
      })}

      {message && (
        <p className={`settings-modal__hint${message.error ? ' settings-modal__hint--error' : ''}`}>{message.text}</p>
      )}

      {items.length > 0 && (
        <div className="settings-modal__actions">
          <button type="button" className="settings-modal__option" onClick={() => void emptyAll()}>
            <Trash2 size={14} /> {t('trash.emptyAll')}
          </button>
        </div>
      )}
    </section>
  )
}
