import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, tryApi } from '../api/client'
import type { SourceIoSettings } from '../types/api'
import { formatSize } from '../utils/format'

export function SourceAccessSection() {
  const { t } = useTranslation()
  const [settings, setSettings] = useState<SourceIoSettings | null>(null)
  const [clearing, setClearing] = useState(false)

  useEffect(() => {
    void (async () => {
      const loaded = await tryApi<SourceIoSettings>('/api/source-io-settings')
      if (loaded) setSettings(loaded)
    })()
  }, [])

  async function updateSettings(patch: Partial<SourceIoSettings>) {
    if (!settings) return
    const merged = { ...settings, ...patch }
    setSettings(merged)
    const saved = await tryApi<SourceIoSettings>('/api/source-io-settings', { method: 'PUT', body: merged })
    if (saved) setSettings(saved)
  }

  async function clearCache() {
    setClearing(true)
    try {
      await api('/api/source-io-settings/preview-cache', { method: 'DELETE' })
      const loaded = await tryApi<SourceIoSettings>('/api/source-io-settings')
      if (loaded) setSettings(loaded)
    } finally {
      setClearing(false)
    }
  }

  return (
    <section className="settings-modal__section">
      <h3 className="settings-modal__section-title">{t('sourceAccess.title')}</h3>
      <p className="settings-modal__hint">{t('sourceAccess.hint')}</p>

      {settings && (
        <>
          <label className="settings-modal__label">
            {t('sourceAccess.smbPoolSize')}
            <input
              className="settings-modal__input"
              type="number"
              min={1}
              max={8}
              value={settings.smb_pool_size}
              onChange={(event) => void updateSettings({ smb_pool_size: Number(event.target.value) })}
            />
          </label>
          <p className="settings-modal__hint">{t('sourceAccess.smbPoolSizeHint')}</p>

          <label className="settings-modal__field">
            <span className="settings-modal__field-label">{t('sourceAccess.cacheEnabled')}</span>
            <input
              type="checkbox"
              checked={settings.preview_cache_enabled}
              onChange={(event) => void updateSettings({ preview_cache_enabled: event.target.checked })}
            />
          </label>
          <p className="settings-modal__hint">{t('sourceAccess.cacheHint')}</p>

          {settings.preview_cache_enabled && (
            <>
              <label className="settings-modal__label">
                {t('sourceAccess.cacheMaxMb')}
                <input
                  className="settings-modal__input"
                  type="number"
                  min={16}
                  max={102400}
                  value={settings.preview_cache_max_mb}
                  onChange={(event) => void updateSettings({ preview_cache_max_mb: Number(event.target.value) })}
                />
              </label>
              <label className="settings-modal__label">
                {t('sourceAccess.cacheMaxAgeDays')}
                <input
                  className="settings-modal__input"
                  type="number"
                  min={0}
                  max={3650}
                  value={settings.preview_cache_max_age_days}
                  onChange={(event) => void updateSettings({ preview_cache_max_age_days: Number(event.target.value) })}
                />
              </label>
              <p className="settings-modal__hint">{t('sourceAccess.cacheCleanupHint')}</p>
            </>
          )}

          <div className="settings-modal__row">
            <p className="settings-modal__hint">
              💾{' '}
              {t('sourceAccess.cacheStats', {
                count: settings.cache_stats.entries,
                size: formatSize(settings.cache_stats.bytes),
              })}
              {' · '}
              {t('sourceAccess.cacheDir', { path: settings.cache_dir })}
            </p>
            <button
              type="button"
              className="settings-modal__option"
              onClick={() => void clearCache()}
              disabled={clearing || settings.cache_stats.entries === 0}
            >
              🧹 {t('sourceAccess.cacheClear')}
            </button>
          </div>
          <p className="settings-modal__hint">{t('sourceAccess.cacheDirHint')}</p>
        </>
      )}
    </section>
  )
}
