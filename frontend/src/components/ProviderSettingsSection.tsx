import { GripVertical, MessageSquare, Pencil, Plus, Trash2, Upload } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, rawApi, tryApi } from '../api/client'
import type {
  ModelImportReport,
  ModelPricing,
  ModelStar,
  ModelStats,
  ProviderEntry,
  ProviderStatus,
  ProviderUsageSummary,
} from '../types/api'
import { ModelExportButton } from './ModelExportButton'
import { ModelImportReportPanel } from './ModelImportReportPanel'
import { QualityBadge, StarRating } from './ModelMeters'
import { ProviderEntryForm } from './ProviderEntryForm'
import { ProviderKeysSection } from './ProviderKeysSection'
import { ModelLink } from './ModelLink'
import { PriceLimitPresets } from './PriceLimitPresets'
import { ProviderUsageSection } from './ProviderUsageSection'
import { countDuplicateEntries, filterPickerEntries, modelKey, starsFor } from '../utils/modelMeters'

type FormValue = ProviderEntry | 'new' | null
type ProvidersResponse = { providers: ProviderStatus[] }

interface CatalogImportResult {
  updated: { provider_type: string; model_name: string }[]
  unchanged: number
}

export function ProviderSettingsSection() {
  const { t } = useTranslation()
  const [entries, setEntries] = useState<ProviderEntry[]>([])
  const [providers, setProviders] = useState<ProviderStatus[]>([])
  const [refreshingCatalogs, setRefreshingCatalogs] = useState(false)
  const [editing, setEditing] = useState<FormValue>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [dragIndex, setDragIndex] = useState<number | null>(null)
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null)
  const [prices, setPrices] = useState<ModelPricing[]>([])
  const [usage, setUsage] = useState<ProviderUsageSummary[]>([])
  // Read-only here: the personal stars and the measured quality score, shown so
  // keep / disable / delete can be decided from the list.
  const [stars, setStars] = useState<ModelStar[]>([])
  const [ratings, setRatings] = useState<ModelStats[]>([])
  const [priceImportMessage, setPriceImportMessage] = useState<string | null>(null)
  const [importReport, setImportReport] = useState<ModelImportReport | null>(null)
  const importInputRef = useRef<HTMLInputElement>(null)
  // List filter (the list is long): word search + input-price cap. Rows keep
  // their place in the full list, so drag-reordering still moves the real order.
  const [filterQuery, setFilterQuery] = useState('')
  const [maxInputPrice, setMaxInputPrice] = useState<number | null>(null)
  const duplicateCount = useMemo(() => countDuplicateEntries(entries), [entries])
  const visibleIds = useMemo(
    () => new Set(filterPickerEntries(entries, prices, { query: filterQuery, provider: '', maxInputPrice }).map((entry) => entry.id)),
    [entries, prices, filterQuery, maxInputPrice],
  )

  async function refresh() {
    const json = await tryApi<{ entries: ProviderEntry[] }>('/api/settings/provider-entries')
    if (json) {
      setEntries(json.entries)
    }
  }

  async function refreshPrices() {
    const json = await tryApi<{ prices: ModelPricing[] }>('/api/settings/model-pricing')
    if (json) {
      setPrices(json.prices)
    }
  }

  // Catalogs refresh themselves at most once a day (backend-side); opening
  // this tab is what triggers that check, `force` is the manual button.
  async function refreshCatalogs(force: boolean) {
    setRefreshingCatalogs(true)
    try {
      const json = await tryApi<ProvidersResponse>(
        `/api/settings/providers/refresh-catalogs${force ? '?force=true' : ''}`,
        { method: 'POST' },
      )
      if (json) setProviders(json.providers)
      // An OpenRouter refresh also updates configured models' prices.
      await refreshPrices()
    } finally {
      setRefreshingCatalogs(false)
    }
  }

  useEffect(() => {
    void refresh()
    void refreshPrices()
    void tryApi<ProvidersResponse>('/api/settings/providers').then((json) => {
      if (json) setProviders(json.providers)
    })
    void tryApi<{ usage: ProviderUsageSummary[] }>('/api/settings/provider-usage').then((json) => {
      if (json) setUsage(json.usage)
    })
    void tryApi<{ stars: ModelStar[] }>('/api/settings/model-stars').then((json) => {
      if (json) setStars(json.stars)
    })
    void tryApi<{ ratings: ModelStats[] }>('/api/settings/model-ratings').then((json) => {
      if (json) setRatings(json.ratings)
    })
    void tryApi<{ report: ModelImportReport | null }>('/api/settings/provider-entries/last-import').then((json) => {
      if (json) setImportReport(json.report)
    })
    void refreshCatalogs(false)
  }, [])

  async function handleToggleEnabled(entry: ProviderEntry, enabled: boolean) {
    setBusyId(entry.id)
    try {
      const body = {
        display_name: entry.display_name,
        enabled,
        vision_model: entry.vision_model,
        text_model: entry.text_model,
        batch_enabled: entry.batch_enabled,
      }
      const saved = await tryApi(`/api/settings/provider-entries/${entry.id}`, { method: 'PUT', body })
      if (saved !== null) await refresh()
    } finally {
      setBusyId(null)
    }
  }

  // Entries that list one provider + model twice (an import once did that).
  // Stars, prices and stats belong to the model, so the server only has to fold
  // the entries' own settings together -- see `provider_entries.merge_duplicates`.
  async function handleMergeDuplicates() {
    if (!window.confirm(t('providerSettings.mergeConfirm'))) return
    try {
      const json = await api<{ removed_entries: number; entries: ProviderEntry[] }>(
        '/api/settings/provider-entries/merge-duplicates',
        { method: 'POST' },
      )
      setEntries(json.entries)
      setPriceImportMessage(t('providerSettings.mergeDone', { removed: json.removed_entries }))
    } catch {
      window.alert(t('providerSettings.mergeError'))
    }
  }

  async function handleDelete(entry: ProviderEntry) {
    if (!window.confirm(t('providerSettings.confirmDelete'))) return
    setBusyId(entry.id)
    try {
      await tryApi(`/api/settings/provider-entries/${entry.id}`, { method: 'DELETE' })
      await refresh()
    } finally {
      setBusyId(null)
    }
  }

  async function handleReorder(fromIndex: number, toIndex: number) {
    if (fromIndex === toIndex) return
    const reordered = [...entries]
    const [moved] = reordered.splice(fromIndex, 1)
    reordered.splice(toIndex, 0, moved)
    await tryApi('/api/settings/provider-entries/reorder', {
      method: 'POST',
      body: { ordered_ids: reordered.map((entry) => entry.id) },
    })
    await refresh()
  }

  async function handleExport(includeKeys: boolean) {
    if (includeKeys && !window.confirm(t('providerSettings.exportConfirm'))) return
    const res = await rawApi(`/api/settings/provider-entries/export${includeKeys ? '?include_keys=true' : ''}`)
    if (!res.ok) return
    const blob = await res.blob()
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = includeKeys ? 'provider-entries-export-with-keys.json' : 'provider-entries-export.json'
    anchor.click()
    URL.revokeObjectURL(url)
  }

  // One import button for both file kinds (user request -- it detects which):
  // this app's own model-list export (merged in, with a change report), or a
  // third-party price catalog (`{"models": {...}}`, prices only).
  async function handleImportFile(file: File) {
    try {
      const parsed = JSON.parse(await file.text())
      const isCatalog = !Array.isArray(parsed.entries) && parsed.models && typeof parsed.models === 'object'
      if (isCatalog) {
        await handleImportPriceFile(file, parsed)
        return
      }
      const hasKeys = Object.keys(parsed.provider_keys ?? {}).length > 0
      if (hasKeys && !window.confirm(t('providerSettings.importConfirm'))) return
      const report = await api<ModelImportReport>('/api/settings/provider-entries/import', {
        method: 'POST',
        body: {
          entries: parsed.entries ?? [],
          model_pricing: parsed.model_pricing ?? [],
          model_stars: parsed.model_stars ?? [],
          provider_keys: parsed.provider_keys ?? {},
        },
      })
      setImportReport(report)
      setPriceImportMessage(null)
      await refresh()
      await refreshPrices()
      const providersJson = await tryApi<ProvidersResponse>('/api/settings/providers')
      if (providersJson) setProviders(providersJson.providers)
    } catch {
      window.alert(t('providerSettings.importError'))
    }
  }

  async function handleImportPriceFile(file: File, parsed?: unknown) {
    setPriceImportMessage(null)
    try {
      const catalog = parsed ?? JSON.parse(await file.text())
      const json = await api<CatalogImportResult>('/api/settings/model-pricing/import-catalog', {
        method: 'POST',
        body: catalog,
      })
      setPriceImportMessage(
        t('modelPricing.importResult', { updated: json.updated.length, unchanged: json.unchanged }),
      )
      await refreshPrices()
    } catch {
      window.alert(t('modelPricing.importError'))
    }
  }

  function priceFor(entry: ProviderEntry): ModelPricing | undefined {
    return entry.vision_model
      ? prices.find((row) => row.provider_type === entry.provider_type && row.model_name === entry.vision_model)
      : undefined
  }

  function usageFor(entry: ProviderEntry): ProviderUsageSummary | undefined {
    return entry.vision_model
      ? usage.find((row) => row.provider_type === entry.provider_type && row.model_name === entry.vision_model)
      : undefined
  }

  function renderSummary(entry: ProviderEntry) {
    const price = priceFor(entry)
    const stats = usageFor(entry)
    const quality = entry.vision_model
      ? ratings.find(
          (row) => modelKey(row.provider_type, row.model_name) === modelKey(entry.provider_type, entry.vision_model),
        )
      : undefined
    const hasPrice = price?.input_per_million != null && price.output_per_million != null
    return (
      <p className="settings-modal__hint provider-entry-row__summary">
        {entry.vision_model && (
          <span className="provider-entry-row__rating">
            <StarRating value={starsFor(entry, stars)} size={12} />
            <QualityBadge quality={quality?.quality} benchF1={quality?.bench_f1} />
            {quality?.quality.score != null && <span>{quality.quality.score}/100</span>}
          </span>
        )}
        {hasPrice ? (
          <span>{t('providerSettings.priceShort', { input: price.input_per_million, output: price.output_per_million })}</span>
        ) : (
          entry.vision_model && <span className="provider-entry-row__no-price">{t('providerSettings.noPrice')}</span>
        )}
        {stats && (
          <span>
            {stats.total_estimated_cost_usd != null
              ? t('providerSettings.usageShortWithCost', {
                  calls: stats.call_count,
                  cost: stats.total_estimated_cost_usd.toFixed(4),
                })
              : t('providerSettings.usageShort', { calls: stats.call_count })}
          </span>
        )}
      </p>
    )
  }

  return (
    <>
      <ProviderKeysSection
        providers={providers}
        refreshing={refreshingCatalogs}
        onChange={setProviders}
        onForceRefresh={() => refreshCatalogs(true)}
      />

      <section className="settings-modal__section">
        <h3 className="settings-modal__section-title">{t('providerSettings.modelsTitle')}</h3>
        <p className="settings-modal__hint">{t('providerSettings.hint')}</p>

        {entries.length === 0 && <p className="settings-modal__hint">{t('providerSettings.empty')}</p>}

        {duplicateCount > 0 && (
          <div className="provider-entry-duplicates" role="alert">
            <span>{t('providerSettings.duplicatesFound', { count: duplicateCount })}</span>
            <button type="button" className="settings-modal__option" onClick={() => void handleMergeDuplicates()}>
              <Trash2 size={14} /> {t('providerSettings.mergeDuplicates')}
            </button>
          </div>
        )}

        {entries.length > 0 && (
          <div className="provider-entry-filter">
            <input
              type="search"
              className="settings-modal__input provider-entry-filter__search"
              placeholder={t('modelFilter.search')}
              aria-label={t('modelFilter.search')}
              value={filterQuery}
              onChange={(event) => setFilterQuery(event.target.value)}
            />
            <PriceLimitPresets value={maxInputPrice} onChange={setMaxInputPrice} />
            <span className="provider-entry-filter__count">
              {t('modelFilter.count', { shown: visibleIds.size, total: entries.length })}
            </span>
          </div>
        )}
        {entries.length > 0 && visibleIds.size === 0 && <p className="settings-modal__hint">{t('modelFilter.none')}</p>}

        {entries.map((entry, index) =>
          !visibleIds.has(entry.id) ? null : (
          <div
            key={entry.id}
            className={[
              'provider-entry-row',
              dragIndex === index ? 'provider-entry-row--dragging' : '',
              dragOverIndex === index && dragIndex !== null && dragIndex !== index ? 'provider-entry-row--drag-over' : '',
            ]
              .filter(Boolean)
              .join(' ')}
            onDragOver={(event) => {
              if (dragIndex === null) return
              event.preventDefault()
              setDragOverIndex(index)
            }}
            onDragLeave={() => setDragOverIndex((current) => (current === index ? null : current))}
            onDrop={(event) => {
              event.preventDefault()
              if (dragIndex !== null) void handleReorder(dragIndex, index)
              setDragIndex(null)
              setDragOverIndex(null)
            }}
          >
            <div className="provider-entry-row__main">
              <div
                className="provider-entry-row__handle"
                draggable
                onDragStart={(event) => {
                  setDragIndex(index)
                  event.dataTransfer.effectAllowed = 'move'
                }}
                onDragEnd={() => {
                  setDragIndex(null)
                  setDragOverIndex(null)
                }}
                aria-label={t('providerSettings.dragHandle')}
                title={t('providerSettings.dragHandle')}
              >
                <GripVertical size={16} />
              </div>

              <div className="provider-entry-row__info">
                <div className="provider-entry-row__title">
                  <span className="settings-modal__field-label provider-entry-row__name">{entry.display_name}</span>
                  <span className="settings-modal__hint provider-entry-row__model">
                    {t(`providers.${entry.provider_type}`)}
                    {/* The name usually already holds the model id -- repeat it only when it doesn't. */}
                    {!entry.vision_model
                      ? `/${t('providerSettings.noModelSelected')}`
                      : !entry.display_name.includes(entry.vision_model) && `/${entry.vision_model}`}
                    <ModelLink providerType={entry.provider_type} modelId={entry.vision_model} />
                    {!entry.has_api_key && ` · ${t('providerSettings.noKeyShort')}`}
                  </span>
                </div>
                {renderSummary(entry)}
                {entry.notes && (
                  <p className="settings-modal__hint provider-entry-row__notes" title={entry.notes}>
                    <MessageSquare size={12} /> {entry.notes}
                  </p>
                )}
              </div>

              <label className="provider-card__toggle" title={t('providerSettings.enabled')}>
                {t('providerSettings.enabled')}
                <input
                  type="checkbox"
                  checked={entry.enabled}
                  onChange={(event) => void handleToggleEnabled(entry, event.target.checked)}
                  disabled={busyId === entry.id}
                />
              </label>

              <div className="settings-modal__actions provider-entry-row__actions">
                <button
                  type="button"
                  className="settings-modal__option settings-modal__option--icon"
                  onClick={() => setEditing(editing !== 'new' && editing?.id === entry.id ? null : entry)}
                  aria-pressed={editing !== 'new' && editing?.id === entry.id}
                  aria-label={t('providerSettings.edit')}
                  title={t('providerSettings.edit')}
                >
                  <Pencil size={14} />
                </button>
                <button
                  type="button"
                  className="settings-modal__option settings-modal__option--icon"
                  onClick={() => void handleDelete(entry)}
                  disabled={busyId === entry.id}
                  aria-label={t('providerSettings.delete')}
                  title={t('providerSettings.delete')}
                >
                  <Trash2 size={14} />
                </button>
              </div>
            </div>

            {editing !== 'new' && editing?.id === entry.id && (
              <ProviderEntryForm
                initial={editing}
                providers={providers}
                prices={prices}
                onCancel={() => setEditing(null)}
                onSaved={async () => {
                  setEditing(null)
                  await refresh()
                  await refreshPrices()
                }}
              />
            )}
          </div>
          ),
        )}

        {editing === 'new' && (
          <ProviderEntryForm
            initial={null}
            providers={providers}
            prices={prices}
            onCancel={() => setEditing(null)}
            onSaved={async () => {
              setEditing(null)
              await refresh()
              await refreshPrices()
            }}
          />
        )}
        {editing === null && (
          <div className="settings-modal__actions">
            <button type="button" className="settings-modal__option" onClick={() => setEditing('new')}>
              <Plus size={14} /> {t('providerSettings.addModel')}
            </button>
            <button type="button" className="settings-modal__option" onClick={() => importInputRef.current?.click()}>
              <Upload size={14} /> {t('providerSettings.import')}
            </button>
            <input
              ref={importInputRef}
              type="file"
              accept="application/json"
              hidden
              onChange={(event) => {
                const file = event.target.files?.[0]
                event.target.value = ''
                if (file) void handleImportFile(file)
              }}
            />
            <ModelExportButton onExport={(includeKeys) => void handleExport(includeKeys)} />
          </div>
        )}
        {priceImportMessage && <p className="settings-modal__hint">{priceImportMessage}</p>}
        {editing === null && <p className="settings-modal__hint">{t('providerSettings.importExportHint')}</p>}
        {importReport && <ModelImportReportPanel report={importReport} />}
      </section>

      <ProviderUsageSection usage={usage} prices={prices} />
    </>
  )
}
