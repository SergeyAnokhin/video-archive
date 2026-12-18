import { Download, Eye, Maximize2, Upload, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useTags } from '../context/TagsContext'
import { api, rawApi, tryApi } from '../api/client'
import type { ProviderEntry, TagDescriptionsImportReport, TaggingSettings } from '../types/api'
import { loadPreviewSampleFileIds } from '../utils/recentlyViewed'
import { ModelStatsTable } from './ModelStatsTable'
import { TagChipEditor } from './TagChipEditor'
import { UserDefinedTagsSection } from './UserDefinedTagsSection'

interface TaggingPreviewImage {
  data_url: string
  width: number
  height: number
}

export function TaggingSettingsSection() {
  const { t } = useTranslation()
  const { tags, refresh: refreshTags } = useTags()
  const [userTagsRefreshKey, setUserTagsRefreshKey] = useState(0)
  const [settings, setSettings] = useState<TaggingSettings | null>(null)
  const [entries, setEntries] = useState<ProviderEntry[]>([])
  const [previewImages, setPreviewImages] = useState<TaggingPreviewImage[] | null>(null)
  const [previewCombined, setPreviewCombined] = useState(false)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [previewFullscreen, setPreviewFullscreen] = useState(false)
  const [descriptionsMessage, setDescriptionsMessage] = useState<string | null>(null)
  const descriptionsInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    void (async () => {
      const loaded = await tryApi<TaggingSettings>('/api/tagging-settings')
      if (loaded) {
        setSettings(loaded)
      }
    })()
  }, [])

  useEffect(() => {
    void (async () => {
      const data = await tryApi<{ entries: ProviderEntry[] }>('/api/settings/provider-entries')
      setEntries((data?.entries ?? []).filter((entry) => entry.enabled))
    })()
  }, [])

  useEffect(() => {
    if (!previewFullscreen) {
      return
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        // Capture phase + stopPropagation so this closes only the fullscreen
        // overlay, not the Settings modal underneath (which has its own,
        // later-firing bubble-phase Escape listener on window).
        event.stopPropagation()
        setPreviewFullscreen(false)
      }
    }
    window.addEventListener('keydown', handleKeyDown, true)
    return () => window.removeEventListener('keydown', handleKeyDown, true)
  }, [previewFullscreen])

  async function handleSaveSettings(next: TaggingSettings) {
    const saved = await tryApi<TaggingSettings>('/api/tagging-settings', {
      method: 'PUT',
      body: next,
    })
    if (saved) {
      setSettings(saved)
    }
  }

  async function handlePreview() {
    if (!settings) {
      return
    }
    setPreviewLoading(true)
    setPreviewError(null)
    try {
      const [fileId] = await loadPreviewSampleFileIds()
      if (!fileId) {
        throw new Error(t('tagging.previewNoVideo'))
      }
      const json = await api<{ images: TaggingPreviewImage[]; combine_into_collage: boolean }>(
        '/api/tagging-settings/preview',
        {
          method: 'POST',
          body: {
            file_id: fileId,
            sample_frame_count: settings.sample_frame_count,
            combine_into_collage: settings.combine_into_collage,
            image_resolution: settings.image_resolution,
          },
        },
      )
      setPreviewImages(json.images)
      setPreviewCombined(json.combine_into_collage)
    } catch (err) {
      setPreviewImages(null)
      setPreviewError(err instanceof Error ? err.message : String(err))
    } finally {
      setPreviewLoading(false)
    }
  }

  // Tag descriptions are edited outside the app (user request): export the
  // name + description pairs, fill them in (typically with an AI chat), import
  // them back. Only tags matched by name get a description.
  async function handleExportDescriptions() {
    const res = await rawApi('/api/tags/descriptions/export')
    if (!res.ok) return
    const url = URL.createObjectURL(await res.blob())
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = 'tag-descriptions.json'
    anchor.click()
    URL.revokeObjectURL(url)
  }

  async function handleImportDescriptions(file: File) {
    try {
      const report = await api<TagDescriptionsImportReport>('/api/tags/descriptions/import', {
        method: 'POST',
        body: JSON.parse(await file.text()),
      })
      setDescriptionsMessage(
        t('tagging.descriptionsImported', { updated: report.updated.length, unchanged: report.unchanged }) +
          (report.unknown.length > 0
            ? ' ' + t('tagging.descriptionsUnknown', { names: report.unknown.join(', ') })
            : ''),
      )
      await refreshTags()
    } catch {
      setDescriptionsMessage(t('tagging.descriptionsImportError'))
    }
  }

  const describedCount = tags.filter((tag) => tag.is_ai_vocabulary && tag.description).length

  return (
    <>
    <section className="settings-modal__section">
      <h3 className="settings-modal__section-title">{t('tagging.title')}</h3>

      <TagChipEditor
        tags={tags}
        onChanged={async () => {
          await refreshTags()
          setUserTagsRefreshKey((key) => key + 1)
        }}
        moveTo="user"
        hintText={t('tagging.vocabularyHint')}
        emptyText={t('tagging.vocabularyEmpty')}
        placeholderText={t('tagging.newTagPlaceholder')}
        descriptionPlaceholderText={t('tagging.newTagDescriptionPlaceholder')}
      />

      <div className="settings-modal__actions">
        <button type="button" className="settings-modal__option" onClick={() => void handleExportDescriptions()}>
          <Download size={14} /> {t('tagging.descriptionsExport')}
        </button>
        <button type="button" className="settings-modal__option" onClick={() => descriptionsInputRef.current?.click()}>
          <Upload size={14} /> {t('tagging.descriptionsImport')}
        </button>
        <input
          ref={descriptionsInputRef}
          type="file"
          accept="application/json"
          hidden
          onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (file) void handleImportDescriptions(file)
          }}
        />
      </div>
      <p className="settings-modal__hint">
        {t('tagging.descriptionsHint', { described: describedCount, total: tags.filter((tag) => tag.is_ai_vocabulary).length })}
      </p>
      {descriptionsMessage && <p className="settings-modal__hint">{descriptionsMessage}</p>}

      {settings && (
        <>
          <div className="settings-modal__row">
            <label className="settings-modal__label">
              {t('tagging.sampleFrameCount')}
              <input
                className="settings-modal__input"
                type="number"
                min={1}
                max={16}
                value={settings.sample_frame_count}
                onChange={(event) => setSettings({ ...settings, sample_frame_count: Number(event.target.value) })}
                onBlur={() => void handleSaveSettings(settings)}
              />
            </label>

            <label className="settings-modal__label">
              {t('tagging.topTagCount')}
              <input
                className="settings-modal__input"
                type="number"
                min={1}
                max={50}
                value={settings.top_tag_count}
                onChange={(event) => setSettings({ ...settings, top_tag_count: Number(event.target.value) })}
                onBlur={() => void handleSaveSettings(settings)}
              />
            </label>

            <label className="settings-modal__label" title={t('tagging.minTagScoreHint')}>
              {t('tagging.minTagScore')}
              <input
                className="settings-modal__input"
                type="number"
                min={0}
                max={100}
                value={settings.min_tag_score}
                onChange={(event) =>
                  setSettings({ ...settings, min_tag_score: Math.min(100, Math.max(0, Number(event.target.value) || 0)) })
                }
                onBlur={() => void handleSaveSettings(settings)}
              />
            </label>
            <p className="settings-modal__hint">{t('tagging.minTagScoreHint')}</p>

            <label className="settings-modal__label">
              {t('tagging.imageResolution')}
              <input
                className="settings-modal__input"
                type="number"
                min={64}
                max={2048}
                step={8}
                value={settings.image_resolution}
                onChange={(event) => setSettings({ ...settings, image_resolution: Number(event.target.value) })}
                onBlur={() => void handleSaveSettings(settings)}
              />
            </label>

            <label className="settings-modal__label">
              {t('tagging.requestTimeoutSeconds')}
              <input
                className="settings-modal__input"
                type="number"
                min={5}
                max={300}
                value={settings.request_timeout_seconds}
                onChange={(event) => setSettings({ ...settings, request_timeout_seconds: Number(event.target.value) })}
                onBlur={() => void handleSaveSettings(settings)}
              />
            </label>
          </div>
          <p className="settings-modal__hint">{t('tagging.imageResolutionHint')}</p>
          <p className="settings-modal__hint">{t('tagging.requestTimeoutSecondsHint')}</p>

          <label className="settings-modal__label">
            {t('tagging.quickTagModel')}
            <select
              className="settings-modal__input"
              value={settings.quick_tag_provider_entry_id ?? ''}
              onChange={(event) => {
                const next = { ...settings, quick_tag_provider_entry_id: event.target.value || null }
                setSettings(next)
                void handleSaveSettings(next)
              }}
            >
              <option value="">{t('tagging.quickTagModelAuto')}</option>
              {entries.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.display_name}
                  {entry.vision_model ? ` — ${entry.vision_model}` : ''}
                </option>
              ))}
            </select>
          </label>
          <p className="settings-modal__hint">{t('tagging.quickTagModelHint')}</p>
          <ModelStatsTable />

          <label className="settings-modal__field">
            <span className="settings-modal__field-label">{t('tagging.combineIntoCollage')}</span>
            <input
              type="checkbox"
              checked={settings.combine_into_collage}
              onChange={(event) => {
                const next = { ...settings, combine_into_collage: event.target.checked }
                setSettings(next)
                void handleSaveSettings(next)
              }}
            />
          </label>

          <div className="tagging-preview">
            <button
              type="button"
              className="settings-modal__option"
              onClick={() => void handlePreview()}
              disabled={previewLoading}
            >
              <Eye size={14} /> {previewLoading ? t('tagging.previewLoading') : t('tagging.previewButton')}
            </button>
            <p className="settings-modal__hint">{t('tagging.previewHint')}</p>
            {previewError && <p className="settings-modal__hint settings-modal__hint--error">{previewError}</p>}

            {previewImages && previewImages.length > 0 && (
              <div className="tagging-preview__result">
                <button
                  type="button"
                  className="settings-modal__option settings-modal__option--icon tagging-preview__fullscreen-trigger"
                  onClick={() => setPreviewFullscreen(true)}
                  aria-label={t('tagging.previewFullscreen')}
                  title={t('tagging.previewFullscreen')}
                >
                  <Maximize2 size={14} />
                </button>
                {previewCombined ? (
                  <div className="tagging-preview__scroll">
                    <div className="tagging-preview__collage">
                      <img src={previewImages[0].data_url} alt="" width={previewImages[0].width} height={previewImages[0].height} />
                      <span className="tagging-preview__caption">
                        {t('tagging.previewDimensions', {
                          width: previewImages[0].width,
                          height: previewImages[0].height,
                        })}
                      </span>
                    </div>
                  </div>
                ) : (
                  <div className="tagging-preview__scroll">
                    <div className="tagging-preview__frames">
                      {previewImages.map((image, index) => (
                        <div key={index} className="tagging-preview__frame">
                          <img src={image.data_url} alt="" width={image.width} height={image.height} />
                          <span className="tagging-preview__caption">
                            {t('tagging.previewDimensions', { width: image.width, height: image.height })}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            {previewFullscreen && previewImages && previewImages.length > 0 && (
              <div className="tagging-preview__fullscreen-overlay" onClick={() => setPreviewFullscreen(false)}>
                <div className="tagging-preview__fullscreen-content" onClick={(event) => event.stopPropagation()}>
                  <button
                    type="button"
                    className="tagging-preview__fullscreen-close"
                    aria-label={t('settings.close')}
                    title={t('settings.close')}
                    onClick={() => setPreviewFullscreen(false)}
                  >
                    <X size={20} />
                  </button>
                  {previewCombined ? (
                    <img
                      className="tagging-preview__fullscreen-image"
                      src={previewImages[0].data_url}
                      alt=""
                      width={previewImages[0].width}
                      height={previewImages[0].height}
                    />
                  ) : (
                    <div className="tagging-preview__fullscreen-frames">
                      {previewImages.map((image, index) => (
                        <img
                          key={index}
                          className="tagging-preview__fullscreen-image"
                          src={image.data_url}
                          alt=""
                          width={image.width}
                          height={image.height}
                        />
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </>
      )}
    </section>
    <UserDefinedTagsSection refreshKey={userTagsRefreshKey} onChanged={refreshTags} />
    </>
  )
}
