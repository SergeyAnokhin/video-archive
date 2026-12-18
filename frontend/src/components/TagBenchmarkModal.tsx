import { ArrowDown, ArrowUp, ChevronDown, ChevronRight, FileText, FlaskConical, Play, RefreshCw, RotateCcw, X } from 'lucide-react'
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, tryApi } from '../api/client'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { usePersistedState } from '../hooks/usePersistedState'
import type {
  FileEntry,
  ModelPricing,
  ModelStar,
  ModelStats,
  ProviderEntry,
  Tag,
  TaggingSettings,
  TagBenchmarkEstimate,
  TagBenchmarkResult,
  TagBenchmarkTag,
} from '../types/api'
import { blendedPrice, modelKey, priceFill, priceFor, starsFor } from '../utils/modelMeters'
import { fileCollageUrl } from '../utils/previewUrl'
import {
  EMPTY_MODEL_FILTERS,
  estimateCost,
  failedModels,
  hasActiveModelFilters,
  nextSort,
  notRunModels,
  orderByMatch,
  sanitizeModelFilters,
  selectModels,
  sortModels,
  summarizeCost,
  uniqueModels,
  type BenchmarkRow,
  type SortKey,
  type SortState,
} from '../utils/tagBenchmark'
import { PriceBattery, QualityBadge, StarRating } from './ModelMeters'
import { TagBadge } from './TagBadge'
import { ModelLink } from './ModelLink'
import { PriceLimitPresets } from './PriceLimitPresets'
import './ConvertDialog.css'
import './TagBenchmarkModal.css'

interface TagBenchmarkModalProps {
  file: FileEntry
  onClose: () => void
}

// The model filters are remembered in this browser (user request: re-running the
// same shortlist of models should not mean re-entering them every time).
const FILTERS_STORAGE_KEY = 'video-archive.tagBenchFilters'
const DEFAULT_THRESHOLD = 50
const DEFAULT_REQUEST_TIMEOUT_SECONDS = 30
const CLIENT_TIMEOUT_MARGIN_SECONDS = 15
// Containers a browser plays natively; anything else shows the preview collage.
const BROWSER_PLAYABLE_EXTENSIONS = ['mp4', 'm4v', 'webm']
// Column headers of the model list, each one a sort button.
const SORT_COLUMNS: { key: SortKey; label: string }[] = [
  { key: 'name', label: 'tagBench.colModel' },
  { key: 'quality', label: 'tagBench.colQuality' },
  { key: 'stars', label: 'tagBench.colStars' },
  { key: 'price', label: 'tagBench.colPrice' },
  { key: 'cost', label: 'tagBench.colCost' },
  { key: 'match', label: 'tagBench.colMatch' },
]

function seconds(ms: number): string {
  return `${(ms / 1000).toFixed(1)} s`
}

function prettyJson(value: unknown): string {
  return value == null ? '' : JSON.stringify(value, null, 2)
}

function percent(value: number): string {
  return `${Math.round(value * 100)}%`
}

function money(value: number): string {
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`
}

function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const detail = (err.detail as { error?: { message?: string } } | null)?.error
    return detail?.message ?? err.message
  }
  if (err instanceof DOMException && err.name === 'AbortError') return fallback
  return err instanceof Error ? err.message : String(err)
}

function rawFromError(err: unknown): { raw_response?: string | null; raw_full_response?: unknown } {
  if (!(err instanceof ApiError)) return {}
  const detail = (err.detail as { error?: { raw_response?: string; raw_full_response?: unknown } } | null)?.error
  return { raw_response: detail?.raw_response, raw_full_response: detail?.raw_full_response }
}

// A dialog on top of the tuning window; Esc closes just this one.
function LayerDialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const { t } = useTranslation()
  useEscapeClose(onClose)
  return (
    <div
      className="tag-bench__layer"
      onClick={(event) => {
        event.stopPropagation()
        onClose()
      }}
    >
      <div
        className="tag-bench__layer-box"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="tag-bench__layer-head">
          <h3 className="tag-bench__section-title">{title}</h3>
          <button type="button" className="tag-bench__icon-btn" aria-label={t('playbackModal.close')} onClick={onClose}>
            <X size={16} />
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}

function MediaPreview({ file }: { file: FileEntry }) {
  const streamUrl = `/api/files/${file.id}/stream`
  if (file.is_image_supported) {
    return <img className="tag-bench__media" src={streamUrl} alt="" />
  }
  if (BROWSER_PLAYABLE_EXTENSIONS.includes(file.extension.toLowerCase().replace('.', ''))) {
    return <video className="tag-bench__media" src={streamUrl} controls preload="metadata" />
  }
  return <img className="tag-bench__media" src={fileCollageUrl(file)} alt="" />
}

// Tag tuning (user request): pick by hand which AI-vocabulary tags belong to
// this image/video, run many models on it and see how closely each model's
// tags match -- best match first -- with an up-front cost estimate. Each
// finished model is stored server-side (`/tag-benchmark/run`) and feeds the
// per-model statistics, so closing the window mid-run keeps what is done.
export function TagBenchmarkModal({ file, onClose }: TagBenchmarkModalProps) {
  const { t } = useTranslation()
  useEscapeClose(onClose)

  const [vocabulary, setVocabulary] = useState<Tag[]>([])
  const [truth, setTruth] = useState<Set<string>>(new Set())
  const [tagQuery, setTagQuery] = useState('')
  const [entries, setEntries] = useState<ProviderEntry[]>([])
  const [entriesLoaded, setEntriesLoaded] = useState(false)
  const [prices, setPrices] = useState<ModelPricing[]>([])
  const [stars, setStars] = useState<ModelStar[]>([])
  const [ratings, setRatings] = useState<ModelStats[]>([])
  const [removed, setRemoved] = useState<Set<string>>(new Set())
  const [storedFilters, setFilters] = usePersistedState(FILTERS_STORAGE_KEY, EMPTY_MODEL_FILTERS, sanitizeModelFilters)
  // null = the default order: finished models by match, then by stars.
  const [sort, setSort] = useState<SortState | null>(null)
  const [threshold, setThreshold] = useState(DEFAULT_THRESHOLD)
  const [estimate, setEstimate] = useState<TagBenchmarkEstimate | null>(null)
  const [estimateError, setEstimateError] = useState<string | null>(null)
  const [rows, setRows] = useState<Record<string, BenchmarkRow>>({})
  const [running, setRunning] = useState(false)
  const [expanded, setExpanded] = useState<string | null>(null)
  const [timeoutSeconds, setTimeoutSeconds] = useState(DEFAULT_REQUEST_TIMEOUT_SECONDS)
  const [zoomedImage, setZoomedImage] = useState<string | null>(null)
  const [showPrompt, setShowPrompt] = useState(false)
  const [inspectId, setInspectId] = useState<string | null>(null)
  const [inspectView, setInspectView] = useState<'message' | 'api'>('message')

  useEffect(() => {
    let cancelled = false
    void tryApi<{ tags: Tag[] }>('/api/tags?active_only=true').then((data) => {
      if (!cancelled) setVocabulary(data?.tags ?? [])
    })
    // Start from what the file already carries -- usually the user's own set.
    void tryApi<{ tags: { tag_id: string; is_ai_vocabulary: boolean }[] }>(`/api/files/${file.id}/tags`).then(
      (data) => {
        if (!cancelled) {
          setTruth(new Set((data?.tags ?? []).filter((tag) => tag.is_ai_vocabulary).map((tag) => tag.tag_id)))
        }
      },
    )
    void tryApi<{ entries: ProviderEntry[] }>('/api/settings/provider-entries')
      .then((data) => {
        if (!cancelled) setEntries((data?.entries ?? []).filter((entry) => entry.enabled))
      })
      .finally(() => {
        if (!cancelled) setEntriesLoaded(true)
      })
    void tryApi<{ prices: ModelPricing[] }>('/api/settings/model-pricing').then((data) => {
      if (!cancelled) setPrices(data?.prices ?? [])
    })
    void tryApi<{ stars: ModelStar[] }>('/api/settings/model-stars').then((data) => {
      if (!cancelled) setStars(data?.stars ?? [])
    })
    void tryApi<{ ratings: ModelStats[] }>('/api/settings/model-ratings').then((data) => {
      if (!cancelled) setRatings(data?.ratings ?? [])
    })
    void tryApi<TaggingSettings>('/api/tagging-settings').then((data) => {
      if (!cancelled && data) {
        setTimeoutSeconds(data.request_timeout_seconds)
        // Start from the user's own minimum score, so the match is judged by
        // the same rule the app uses to keep tags.
        if (data.min_tag_score > 0) setThreshold(data.min_tag_score)
      }
    })
    api<TagBenchmarkEstimate>(`/api/files/${file.id}/tag-benchmark/estimate`, { method: 'POST' })
      .then((data) => {
        if (!cancelled) setEstimate(data)
      })
      .catch((err) => {
        if (!cancelled) setEstimateError(errorMessage(err, t('tagBench.estimateFailed')))
      })
    return () => {
      cancelled = true
    }
  }, [file.id, t])

  const providers = useMemo<string[]>(() => [...new Set(uniqueModels(entries).map((entry) => entry.provider_type))].sort(), [entries])
  // A remembered provider that is no longer configured must not hide everything.
  const filters = useMemo(
    () => ({ ...storedFilters, provider: providers.includes(storedFilters.provider) ? storedFilters.provider : '' }),
    [storedFilters, providers],
  )
  const models = useMemo(
    () => selectModels(entries, prices, stars, removed, filters),
    [entries, prices, stars, removed, filters],
  )
  const ordered = useMemo(
    () => (sort ? sortModels(models, sort, { prices, stars, ratings, estimate, rows }) : orderByMatch(models, rows)),
    [models, rows, sort, prices, stars, ratings, estimate],
  )
  // The price battery is relative to the most expensive of all listed models,
  // so filtering the list does not rescale it.
  const allCosts = useMemo(
    () =>
      uniqueModels(entries)
        .map((entry) => blendedPrice(priceFor(entry, prices)))
        .filter((value): value is number => value != null),
    [entries, prices],
  )
  const hiddenCount = uniqueModels(entries).length - models.length
  const cost = useMemo(() => summarizeCost(estimate, models, prices), [estimate, models, prices])
  const vocabularyById = useMemo(() => new Map(vocabulary.map((tag) => [tag.id, tag])), [vocabulary])

  const visibleTags = useMemo(() => {
    const query = tagQuery.trim().toLowerCase()
    return query ? vocabulary.filter((tag) => tag.display_name.toLowerCase().includes(query)) : vocabulary
  }, [vocabulary, tagQuery])

  const rowList = Object.values(rows)
  const inspectedEntry = inspectId ? entries.find((entry) => entry.id === inspectId) : undefined
  const inspectedRow = inspectId ? rows[inspectId] : undefined
  const inspected =
    inspectedEntry && (inspectedRow?.status === 'done' || inspectedRow?.status === 'error')
      ? {
          entry: inspectedEntry,
          row: inspectedRow,
          result: inspectedRow.status === 'done' ? inspectedRow.result : null,
          raw_response: inspectedRow.status === 'done' ? inspectedRow.result.raw_response : inspectedRow.raw_response,
          raw_full_response:
            inspectedRow.status === 'done' ? inspectedRow.result.raw_full_response : inspectedRow.raw_full_response,
        }
      : null
  const doneCount = rowList.filter((row) => row.status === 'done').length
  const failedCount = rowList.filter((row) => row.status === 'error').length
  const waitingCount = rowList.filter((row) => row.status === 'pending' || row.status === 'running').length
  const actualCost = Object.values(rows).reduce(
    (sum, row) => sum + (row.status === 'done' ? (row.result.cost_usd ?? 0) : 0),
    0,
  )

  function toggleTag(tagId: string) {
    setTruth((current) => {
      const next = new Set(current)
      if (next.has(tagId)) next.delete(tagId)
      else next.add(tagId)
      return next
    })
  }

  function setRow(entryId: string, row: BenchmarkRow) {
    setRows((current) => ({ ...current, [entryId]: row }))
  }

  async function runOne(entry: ProviderEntry) {
    setRow(entry.id, { status: 'running' })
    try {
      const result = await api<TagBenchmarkResult>(`/api/files/${file.id}/tag-benchmark/run`, {
        method: 'POST',
        body: { provider_entry_id: entry.id, truth_tag_ids: [...truth], threshold },
        timeoutMs: (timeoutSeconds + CLIENT_TIMEOUT_MARGIN_SECONDS) * 1000,
      })
      setRow(entry.id, { status: 'done', result })
    } catch (err) {
      setRow(entry.id, { status: 'error', message: errorMessage(err, t('tagLab.runTimedOut')), ...rawFromError(err) })
    }
  }

  // Every model is asked at once and each row updates the moment its own
  // answer (or error) arrives.
  async function runBatch(queue: ProviderEntry[]) {
    setRunning(true)
    setExpanded(null)
    await Promise.all(queue.map((entry) => runOne(entry)))
    setRunning(false)
    void refreshRatings()
  }

  function handleRun() {
    const queue = [...models]
    setRows(Object.fromEntries(queue.map((entry) => [entry.id, { status: 'running' } as BenchmarkRow])))
    return runBatch(queue)
  }

  // Partial runs keep every other row as it is: only the models that errored,
  // or only those not asked yet (e.g. after loosening the price filter).
  const retryQueue = failedModels(models, rows)
  const remainingQueue = rowList.length > 0 ? notRunModels(models, rows) : []

  // Re-asks one model (after an error, or to repeat it) without touching the others.
  async function handleRetry(entry: ProviderEntry) {
    await runOne(entry)
    void refreshRatings()
  }

  // Personal 1-5 star verdict (null clears it), same endpoint as Tag Lab. It is
  // shared by every entry of that model, and the list re-sorts at once.
  async function handleRateModel(entry: ProviderEntry, value: number | null) {
    if (!entry.vision_model) return
    const data = await tryApi<{ stars: ModelStar[] }>('/api/settings/model-stars', {
      method: 'PUT',
      body: { provider_type: entry.provider_type, model_name: entry.vision_model, stars: value },
    })
    if (data) setStars(data.stars)
  }

  function refreshRatings() {
    return tryApi<{ ratings: ModelStats[] }>('/api/settings/model-ratings').then((data) => {
      if (data) setRatings(data.ratings)
    })
  }

  function renderResultTags(label: string, tone: string, items: TagBenchmarkTag[]) {
    if (items.length === 0) return null
    return (
      <div className={`tag-bench__result-group tag-bench__result-group--${tone}`}>
        <span className="tag-bench__result-label">{label}</span>
        {items.map((item) => (
          <TagBadge
            key={item.tag_id}
            displayName={item.display_name}
            color={vocabularyById.get(item.tag_id)?.color}
            scoreLabel={`${item.score}%`}
          />
        ))}
      </div>
    )
  }

  function renderSortHeader({ key, label }: { key: SortKey; label: string }) {
    const active = sort?.key === key ? sort.dir : null
    return (
      <button
        key={key}
        type="button"
        className={`tag-bench__sort tag-bench__sort--${key}${active ? ' tag-bench__sort--active' : ''}`}
        title={t('tagBench.sortTooltip')}
        onClick={() => setSort(nextSort(sort, key))}
      >
        {t(label)}
        {active === 'asc' && <ArrowUp size={11} />}
        {active === 'desc' && <ArrowDown size={11} />}
      </button>
    )
  }

  function renderRow(entry: ProviderEntry) {
    const row = rows[entry.id]
    const price = priceFor(entry, prices)
    const expectedCost = estimate ? estimateCost(estimate, price) : null
    const history = ratings.find((item) => modelKey(item.provider_type, item.model_name) === modelKey(entry.provider_type, entry.vision_model))
    const blended = blendedPrice(price)
    const result = row?.status === 'done' ? row.result : null
    const isOpen = expanded === entry.id

    return (
      <li key={entry.id} className="tag-bench__model">
        <div className="tag-bench__model-row">
          <span className="tag-bench__name-cell">
            <button
              type="button"
              className="tag-bench__icon-btn tag-bench__remove"
              aria-label={t('tagBench.removeModel')}
              title={t('tagBench.removeModel')}
              disabled={running}
              onClick={() => setRemoved((current) => new Set(current).add(entry.id))}
            >
              <X size={12} />
            </button>
            <button
              type="button"
              className="tag-bench__model-name"
              disabled={!result}
              aria-expanded={isOpen}
              onClick={() => setExpanded(isOpen ? null : entry.id)}
            >
              <span className="tag-bench__chevron">
                {result ? isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} /> : null}
              </span>
              <span className="tag-bench__model-title">
                <span className="tag-bench__provider">{entry.provider_type}</span>
                <span className="tag-bench__slash">/</span>
                {entry.vision_model}
              </span>
            </button>
            <ModelLink providerType={entry.provider_type} modelId={entry.vision_model} />
          </span>
          <span className="tag-bench__quality">
            <QualityBadge quality={history?.quality} benchF1={history?.bench_f1} />
            {history?.quality.score != null && <span className="tag-bench__muted">{history.quality.score}</span>}
          </span>
          <StarRating value={starsFor(entry, stars)} size={11} onChange={(value) => void handleRateModel(entry, value)} />
          <span className="tag-bench__price" title={t('tagBench.priceTooltip')}>
            <span className="tag-bench__price-text">
              {price?.input_per_million != null && price.output_per_million != null
                ? `$${price.input_per_million} / $${price.output_per_million}`
                : t('tagBench.noPrice')}
            </span>
            {blended != null && (
              <PriceBattery
                fill={priceFill(blended, allCosts)}
                title={t('tagLab.priceBatteryTooltip', { cost: blended.toFixed(2) })}
              />
            )}
          </span>
          <span className="tag-bench__cost" title={t('tagBench.callCostTooltip')}>
            {result?.cost_usd != null
              ? money(result.cost_usd)
              : expectedCost != null
                ? `≈ ${money(expectedCost)}`
                : '—'}
          </span>
          <span className="tag-bench__status">
            {!row && history?.bench_f1 != null && (
              <span className="tag-bench__history" title={t('tagBench.historyTooltip', { count: history.bench_files })}>
                🎯 {percent(history.bench_f1)}
              </span>
            )}
            {row?.status === 'pending' && <span className="tag-bench__muted">{t('tagBench.pending')}</span>}
            {row?.status === 'running' && <span className="tag-bench__muted">⏳ {t('tagBench.runningModel')}</span>}
            {row?.status === 'error' && (
              <span className="tag-bench__error" title={row.message}>
                ❌ {row.message}
              </span>
            )}
            {result && (
              <span
                className="tag-bench__match"
                title={t('tagBench.matchTooltip', {
                  precision: percent(result.precision),
                  recall: percent(result.recall),
                })}
              >
                <span className="tag-bench__bar">
                  <span className="tag-bench__bar-fill" style={{ width: percent(result.f1) }} />
                </span>
                <strong>{percent(result.f1)}</strong>
                <span className="tag-bench__muted">
                  {t('tagBench.matchCounts', {
                    matched: result.matched.length,
                    extra: result.extra.length,
                    missed: result.missed.length,
                  })}
                </span>
              </span>
            )}
          </span>
          <span className="tag-bench__actions">
            {row?.status === 'error' && (
              <button
                type="button"
                className="tag-bench__icon-btn"
                aria-label={t('tagBench.retry')}
                title={t('tagBench.retry')}
                onClick={() => void handleRetry(entry)}
              >
                <RefreshCw size={12} />
              </button>
            )}
            {(row?.status === 'done' || row?.status === 'error') && (
              <button
                type="button"
                className="tag-bench__icon-btn"
                aria-label={t('tagBench.inspect')}
                title={t('tagBench.inspect')}
                onClick={() => setInspectId(entry.id)}
              >
                <FileText size={12} />
              </button>
            )}
          </span>
        </div>
        {result && isOpen && (
          <div className="tag-bench__details">
            {renderResultTags(t('tagBench.matched'), 'ok', result.matched)}
            {renderResultTags(t('tagBench.extra'), 'extra', result.extra)}
            {renderResultTags(t('tagBench.missed'), 'missed', result.missed)}
          </div>
        )}
      </li>
    )
  }

  return (
    <div className="convert-dialog-overlay" onClick={onClose}>
      <div
        className="tag-bench"
        role="dialog"
        aria-modal="true"
        aria-label={t('tagBench.title')}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="tag-bench__header">
          <h2 className="convert-dialog__title tag-bench__title">
            <FlaskConical size={18} /> {t('tagBench.title')}
            <span className="tag-bench__filename">{file.file_name}</span>
          </h2>
          <button type="button" className="tag-bench__icon-btn" aria-label={t('playbackModal.close')} onClick={onClose}>
            <X size={18} />
          </button>
        </div>

        <div className="tag-bench__body">
          <section className="tag-bench__left">
            <div className="tag-bench__media-wrap">
              <MediaPreview file={file} />
            </div>

            <div className="tag-bench__tags">
              <div className="tag-bench__section-head">
                <h3 className="tag-bench__section-title">
                  {t('tagBench.truthTitle')} <span className="tag-bench__muted">({truth.size})</span>
                </h3>
                <input
                  className="tag-bench__input"
                  type="search"
                  placeholder={t('tagBench.tagSearch')}
                  value={tagQuery}
                  onChange={(event) => setTagQuery(event.target.value)}
                />
                <button
                  type="button"
                  className="tag-bench__icon-btn"
                  title={t('tagBench.clearTags')}
                  aria-label={t('tagBench.clearTags')}
                  disabled={truth.size === 0 || running}
                  onClick={() => setTruth(new Set())}
                >
                  <RotateCcw size={12} />
                </button>
              </div>
              <p className="convert-dialog__hint">{t('tagBench.truthHint')}</p>
              {vocabulary.length === 0 && <p className="convert-dialog__hint">{t('tagBench.noVocabulary')}</p>}
              <div className="tag-bench__tag-list">
                {visibleTags.map((tag) => (
                  <TagBadge
                    key={tag.id}
                    displayName={tag.display_name}
                    color={tag.color}
                    inactive={!truth.has(tag.id)}
                    title={tag.description || undefined}
                    onClick={running ? undefined : () => toggleTag(tag.id)}
                  />
                ))}
              </div>
            </div>

            <div className="tag-bench__sent">
              <span className="tag-bench__sent-title" title={t('tagBench.sentHint')}>
                📤 {t('tagBench.sentTitle')}
              </span>
              {estimateError && <span className="tag-bench__error">{estimateError}</span>}
              {!estimate && !estimateError && <span className="tag-bench__muted">…</span>}
              {estimate?.images.map((image, index) => (
                <button
                  key={index}
                  type="button"
                  className="tag-bench__thumb"
                  title={t('tagBench.sentImageTooltip', { width: image.width, height: image.height })}
                  onClick={() => setZoomedImage(image.data_url)}
                >
                  <img src={image.data_url} alt="" />
                </button>
              ))}
              {estimate && (
                <button type="button" className="tag-bench__link" onClick={() => setShowPrompt(true)}>
                  {t('tagBench.showPrompt')}
                </button>
              )}
            </div>
          </section>

          <section className="tag-bench__right">
            <div className="tag-bench__filters">
              <label className="tag-bench__filter">
                {t('tagBench.minStars')}
                <select
                  className="tag-bench__input"
                  value={filters.minStars}
                  onChange={(event) => setFilters({ ...filters, minStars: Number(event.target.value) })}
                >
                  {[0, 1, 2, 3, 4, 5].map((value) => (
                    <option key={value} value={value}>
                      {value === 0 ? t('tagBench.anyStars') : `${value}★+`}
                    </option>
                  ))}
                </select>
              </label>
              <label className="tag-bench__filter" title={t('tagBench.maxPriceTooltip')}>
                {t('tagBench.maxPrice')}
                <input
                  className="tag-bench__input tag-bench__input--narrow"
                  type="number"
                  min={0}
                  step="any"
                  placeholder="—"
                  value={filters.maxPrice}
                  onChange={(event) => setFilters({ ...filters, maxPrice: event.target.value })}
                />
              </label>
              <PriceLimitPresets
                value={Number.isNaN(Number.parseFloat(filters.maxPrice)) ? null : Number.parseFloat(filters.maxPrice)}
                onChange={(limit) => setFilters({ ...filters, maxPrice: limit == null ? '' : String(limit) })}
              />
              {providers.length > 1 && (
                <select
                  className="tag-bench__input"
                  aria-label={t('tagLab.providerFilter')}
                  value={filters.provider}
                  onChange={(event) => setFilters({ ...filters, provider: event.target.value })}
                >
                  <option value="">{t('tagLab.allProviders')}</option>
                  {providers.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              )}
              <input
                className="tag-bench__input tag-bench__input--grow"
                type="search"
                placeholder={t('tagBench.modelSearch')}
                value={filters.query}
                onChange={(event) => setFilters({ ...filters, query: event.target.value })}
              />
              {hasActiveModelFilters(filters) && (
                <button
                  type="button"
                  className="tag-bench__link"
                  title={t('modelFilter.resetTooltip')}
                  onClick={() => setFilters(EMPTY_MODEL_FILTERS)}
                >
                  {t('modelFilter.reset')}
                </button>
              )}
              {removed.size > 0 && (
                <button type="button" className="tag-bench__link" disabled={running} onClick={() => setRemoved(new Set())}>
                  {t('tagBench.restoreRemoved', { count: removed.size })}
                </button>
              )}
            </div>

            {entriesLoaded && entries.length === 0 && (
              <p className="convert-dialog__hint convert-dialog__hint--warning">{t('tagLab.modelEmptyHint')}</p>
            )}
            {hiddenCount > 0 && (
              <p className="convert-dialog__hint">{t('tagBench.hiddenModels', { count: hiddenCount })}</p>
            )}
            <ul className="tag-bench__models">
              <li className="tag-bench__model tag-bench__model--head" role="presentation">
                <div className="tag-bench__model-row">
                  {SORT_COLUMNS.map(renderSortHeader)}
                  <span />
                </div>
              </li>
              {ordered.map(renderRow)}
            </ul>

            <div className="tag-bench__footer">
              <div className="tag-bench__summary">
                {estimateError && <span className="tag-bench__error">{estimateError}</span>}
                {cost && (
                  <span title={t('tagBench.costHint')}>
                    💰 {t('tagBench.estimatedTotal', { count: models.length, cost: money(cost.total) })}
                    {cost.unpriced > 0 && (
                      <span className="tag-bench__muted"> {t('tagBench.unpriced', { count: cost.unpriced })}</span>
                    )}
                  </span>
                )}
                {rowList.length > 0 && (
                  <span className="tag-bench__progress">
                    <span className="tag-bench__bar tag-bench__bar--wide">
                      <span
                        className="tag-bench__bar-fill"
                        style={{ width: percent((doneCount + failedCount) / rowList.length) }}
                      />
                    </span>
                    {t('tagBench.progress', {
                      done: doneCount,
                      failed: failedCount,
                      waiting: waitingCount,
                      total: rowList.length,
                    })}
                  </span>
                )}
                {doneCount > 0 && (
                  <span>
                    🧾 {t('tagBench.actualTotal', { done: doneCount, cost: money(actualCost) })}{' '}
                    <span className="tag-bench__muted">{t('tagBench.savedToStats')}</span>
                  </span>
                )}
              </div>
              <label className="tag-bench__filter" title={t('tagBench.thresholdTooltip')}>
                {t('tagBench.threshold')}
                <input
                  className="tag-bench__input tag-bench__input--narrow"
                  type="number"
                  min={1}
                  max={100}
                  value={threshold}
                  disabled={running}
                  onChange={(event) => setThreshold(Math.min(100, Math.max(1, Number(event.target.value) || 1)))}
                />
              </label>
              {retryQueue.length > 0 && (
                <button
                  type="button"
                  className="convert-dialog__button"
                  disabled={running || truth.size === 0}
                  title={t('tagBench.retryFailedTooltip')}
                  onClick={() => void runBatch(retryQueue)}
                >
                  <RefreshCw size={14} /> {t('tagBench.retryFailed', { count: retryQueue.length })}
                </button>
              )}
              {remainingQueue.length > 0 && (
                <button
                  type="button"
                  className="convert-dialog__button"
                  disabled={running || truth.size === 0}
                  title={t('tagBench.runRemainingTooltip')}
                  onClick={() => void runBatch(remainingQueue)}
                >
                  <Play size={14} /> {t('tagBench.runRemaining', { count: remainingQueue.length })}
                </button>
              )}
              <button
                type="button"
                className="convert-dialog__button convert-dialog__button--primary"
                disabled={running || models.length === 0 || truth.size === 0}
                title={truth.size === 0 ? t('tagBench.pickTagsFirst') : undefined}
                onClick={() => void handleRun()}
              >
                <Play size={14} /> {t('tagBench.run', { count: models.length })}
              </button>
            </div>
          </section>
        </div>
      </div>

      {zoomedImage && (
        <LayerDialog title={t('tagBench.sentTitle')} onClose={() => setZoomedImage(null)}>
          <img src={zoomedImage} alt="" className="tag-bench__zoom" />
        </LayerDialog>
      )}

      {showPrompt && estimate && (
        <LayerDialog title={t('tagBench.promptTitle')} onClose={() => setShowPrompt(false)}>
          <p className="convert-dialog__hint">{t('tagBench.promptHint')}</p>
          <pre className="tag-bench__pre">{estimate.prompt}</pre>
        </LayerDialog>
      )}

      {inspected && (
        <LayerDialog
          title={`${inspected.entry.provider_type} / ${inspected.entry.vision_model}`}
          onClose={() => setInspectId(null)}
        >
          <p className="tag-bench__meta">
            {inspected.result && (
              <>
                ⏱ {seconds(inspected.result.duration_ms)} · 🔢 {inspected.result.tokens_in ?? '—'} →{' '}
                {inspected.result.tokens_out ?? '—'} ·{' '}
                💰 {inspected.result.cost_usd != null ? money(inspected.result.cost_usd) : '—'}
              </>
            )}
          </p>
          {inspected.row.status === 'error' && (
            <p className="tag-bench__error" role="alert">
              ❌ {inspected.row.message}
            </p>
          )}
          <div className="tag-bench__tabs" role="tablist">
            {(['message', 'api'] as const).map((view) => (
              <button
                key={view}
                type="button"
                role="tab"
                aria-selected={inspectView === view}
                className={`tag-bench__tab${inspectView === view ? ' tag-bench__tab--active' : ''}`}
                onClick={() => setInspectView(view)}
              >
                {t(view === 'message' ? 'tagBench.viewMessage' : 'tagBench.viewApi')}
              </button>
            ))}
          </div>
          <pre className="tag-bench__pre">
            {(inspectView === 'message' ? inspected.raw_response : prettyJson(inspected.raw_full_response)) ||
              t('tagBench.nothingReceived')}
          </pre>
        </LayerDialog>
      )}
    </div>
  )
}
