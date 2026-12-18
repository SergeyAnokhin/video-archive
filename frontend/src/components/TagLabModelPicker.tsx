import { ChevronDown } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { ModelPricing, ModelStar, ModelStats, ProviderEntry } from '../types/api'
import { usePersistedState } from '../hooks/usePersistedState'
import { hasPrimaryKeyboard } from '../utils/hotkeys'
import {
  blendedPrice,
  EMPTY_PICKER_FILTERS,
  filterPickerEntries,
  inputPriceRange,
  isRedundantName,
  modelKey,
  PRICE_SLIDER_STEPS,
  priceFill,
  priceFor,
  priceFromSlider,
  sanitizePickerFilters,
  sliderPositionFor,
  sortByStars,
  starsFor,
} from '../utils/modelMeters'
import { ModelLink } from './ModelLink'
import { PriceBattery, QualityBadge, StarRating } from './ModelMeters'
import { PriceLimitPresets } from './PriceLimitPresets'

const FILTERS_STORAGE_KEY = 'video-archive.tagLabModelFilters'

interface TagLabModelPickerProps {
  entries: ProviderEntry[]
  prices: ModelPricing[]
  ratings: ModelStats[]
  stars: ModelStar[]
  value: string
  onChange: (id: string) => void
  disabled: boolean
}

function statsFor(entry: ProviderEntry, ratings: ModelStats[]): ModelStats | undefined {
  return entry.vision_model
    ? ratings.find((row) => modelKey(row.provider_type, row.model_name) === modelKey(entry.provider_type, entry.vision_model))
    : undefined
}

// Row content shared between the closed toggle and each open-list option.
// One line per model (user request: the list outgrew the screen) on a
// fixed-column grid (everything one above the other down the list): quality
// badge | name (+ muted provider/model when it adds something) | personal
// stars | $in/$out | price battery.
// A column without data stays an empty cell so the others don't shift. A
// native <option> can't carry this, hence a custom popover instead of
// <select> below.
function ModelRow({
  entry,
  prices,
  ratings,
  stars,
  allCosts,
}: {
  entry: ProviderEntry
  prices: ModelPricing[]
  ratings: ModelStats[]
  stars: ModelStar[]
  allCosts: number[]
}) {
  const { t } = useTranslation()
  const hasCustomName = !isRedundantName(entry)
  const price = priceFor(entry, prices)
  const stats = statsFor(entry, ratings)
  const cost = blendedPrice(price)
  return (
    <span className="tag-lab-model-picker__row" title={`${entry.display_name} — ${entry.provider_type}/${entry.vision_model ?? '?'}`}>
      <span className="tag-lab-model-picker__cell">
        <QualityBadge quality={stats?.quality} benchF1={stats?.bench_f1} />
      </span>

      <span className="tag-lab-model-picker__name">
        {hasCustomName && <span className="tag-lab-model-picker__custom-name">{entry.display_name}</span>}
        <span className="tag-lab-model-picker__pair">
          <span className="tag-lab-model-picker__provider">{entry.provider_type}</span>
          <span className="tag-lab-model-picker__slash">/</span>
          <span className="tag-lab-model-picker__model">{entry.vision_model ?? '?'}</span>
          <ModelLink providerType={entry.provider_type} modelId={entry.vision_model} insideButton />
        </span>
      </span>

      <span className="tag-lab-model-picker__cell">
        <StarRating value={starsFor(entry, stars)} size={11} />
      </span>

      <span className="tag-lab-model-picker__cell tag-lab-model-picker__price">
        {price?.input_per_million != null && price.output_per_million != null && (
          <>
            <span className="tag-lab-model-picker__price-in">${price.input_per_million}</span>
            <span className="tag-lab-model-picker__price-slash">/</span>
            <span className="tag-lab-model-picker__price-out">${price.output_per_million}</span>
          </>
        )}
      </span>
      <span className="tag-lab-model-picker__cell">
        {cost != null && (
          <PriceBattery
            fill={priceFill(cost, allCosts)}
            title={t('tagLab.priceBatteryTooltip', { cost: cost.toFixed(2) })}
          />
        )}
      </span>
    </span>
  )
}

interface ListPosition {
  top: number
  left: number
  width: number
  maxHeight: number
}

export function TagLabModelPicker({ entries, prices, ratings, stars, value, onChange, disabled }: TagLabModelPickerProps) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [listPosition, setListPosition] = useState<ListPosition | null>(null)
  // Remembered between openings and visits (user request: re-running the same
  // shortlist of models should not mean re-entering the filters). The price
  // limit ($ / 1M input tokens, null = none) is stored as the number itself:
  // the preset buttons set it directly, the slider maps its position onto it.
  const [filters, setFilters] = usePersistedState(FILTERS_STORAGE_KEY, EMPTY_PICKER_FILTERS, sanitizePickerFilters)
  const { query, maxInputPrice } = filters
  const setQuery = (next: string) => setFilters((current) => ({ ...current, query: next }))
  const setProvider = (next: string) => setFilters((current) => ({ ...current, provider: next }))
  const setMaxInputPrice = (next: number | null) => setFilters((current) => ({ ...current, maxInputPrice: next }))
  const containerRef = useRef<HTMLDivElement | null>(null)
  const toggleRef = useRef<HTMLButtonElement | null>(null)
  const selectedEntry = entries.find((entry) => entry.id === value) ?? null
  // Personal stars first, the entries' own priority order within a group.
  const sortedEntries = useMemo(() => sortByStars(entries, stars), [entries, stars])
  // The price battery is relative to the most expensive listed model.
  const allCosts = useMemo(
    () => entries.map((entry) => blendedPrice(priceFor(entry, prices))).filter((cost): cost is number => cost != null),
    [entries, prices],
  )

  const providers = useMemo<string[]>(() => [...new Set(entries.map((entry) => entry.provider_type))].sort(), [entries])
  const priceRange = useMemo(() => inputPriceRange(entries, prices), [entries, prices])
  // A remembered provider that is no longer configured must not hide everything.
  const provider = providers.includes(filters.provider) ? filters.provider : ''
  const visibleEntries = useMemo(
    () => filterPickerEntries(sortedEntries, prices, { query, provider, maxInputPrice }),
    [sortedEntries, prices, query, provider, maxInputPrice],
  )
  const filtersActive = query.trim() !== '' || provider !== '' || maxInputPrice != null

  function handleToggle() {
    setOpen((current) => !current)
  }

  useEffect(() => {
    if (!open) return
    function handleClickOutside(event: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [open])

  // Fixed positioning (computed here, relative to the viewport) instead of
  // absolute-inside-the-modal (user request -- the modal body scrolls, so an
  // absolutely positioned list got clipped by it and grew its own inner
  // scrollbar on top of the modal's, producing two visible scrollbars for
  // one dropdown). Recomputed on scroll/resize so it tracks the toggle.
  useEffect(() => {
    if (!open) return
    function updatePosition() {
      const rect = toggleRef.current?.getBoundingClientRect()
      if (!rect) return
      const margin = 8
      const spaceBelow = window.innerHeight - rect.bottom - margin
      setListPosition({
        top: rect.bottom + 4,
        left: rect.left,
        width: rect.width,
        maxHeight: Math.max(120, spaceBelow),
      })
    }
    updatePosition()
    window.addEventListener('resize', updatePosition)
    window.addEventListener('scroll', updatePosition, true)
    return () => {
      window.removeEventListener('resize', updatePosition)
      window.removeEventListener('scroll', updatePosition, true)
    }
  }, [open])

  return (
    <div className="tag-lab-model-picker" ref={containerRef}>
      <button
        ref={toggleRef}
        type="button"
        className="tag-lab-model-picker__toggle convert-dialog__input"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={t('tagLab.modelLabel')}
        disabled={disabled}
        onClick={handleToggle}
      >
        {selectedEntry ? (
          <ModelRow entry={selectedEntry} prices={prices} ratings={ratings} stars={stars} allCosts={allCosts} />
        ) : (
          <span className="tag-lab-model-picker__placeholder">{t('providerSettings.noModelSelected')}</span>
        )}
        <ChevronDown size={14} className="tag-lab-model-picker__chevron" />
      </button>

      {open && listPosition && (
        <div
          className="tag-lab-model-picker__list"
          style={{
            top: listPosition.top,
            left: listPosition.left,
            width: listPosition.width,
            maxHeight: listPosition.maxHeight,
          }}
        >
          <div className="tag-lab-model-picker__filters">
            <div className="tag-lab-model-picker__filter-row">
              <input
                type="search"
                className="convert-dialog__input tag-lab-model-picker__search"
                placeholder={t('tagLab.modelSearch')}
                aria-label={t('tagLab.modelSearch')}
                value={query}
                autoFocus={hasPrimaryKeyboard()}
                onChange={(event) => setQuery(event.target.value)}
              />
              {providers.length > 1 && (
                <select
                  className="convert-dialog__input tag-lab-model-picker__provider-filter"
                  aria-label={t('tagLab.providerFilter')}
                  value={provider}
                  onChange={(event) => setProvider(event.target.value)}
                >
                  <option value="">{t('tagLab.allProviders')}</option>
                  {providers.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              )}
            </div>
            <div className="tag-lab-model-picker__filter-row tag-lab-model-picker__filter-row--wrap">
              <PriceLimitPresets value={maxInputPrice} onChange={setMaxInputPrice} />
              {priceRange && (
                <label className="tag-lab-model-picker__price-filter" title={t('tagLab.priceLimitTooltip')}>
                  <input
                    type="range"
                    min={0}
                    max={PRICE_SLIDER_STEPS}
                    step={1}
                    aria-label={t('tagLab.priceLimit')}
                    value={sliderPositionFor(maxInputPrice, priceRange)}
                    onChange={(event) => setMaxInputPrice(priceFromSlider(Number(event.target.value), priceRange))}
                  />
                  <output>{maxInputPrice != null ? `$${maxInputPrice}` : t('tagLab.priceLimitAny')}</output>
                </label>
              )}
              <span className="tag-lab-model-picker__count">
                {filtersActive && (
                  <button
                    type="button"
                    className="tag-lab-model-picker__reset"
                    title={t('modelFilter.resetTooltip')}
                    onClick={() => setFilters(EMPTY_PICKER_FILTERS)}
                  >
                    {t('modelFilter.reset')}
                  </button>
                )}
                {t('tagLab.modelCount', { shown: visibleEntries.length, total: entries.length })}
              </span>
            </div>
          </div>
          <div className="tag-lab-model-picker__options" role="listbox">
            {visibleEntries.length === 0 && <p className="tag-lab-model-picker__empty">{t('tagLab.noModelsFound')}</p>}
            {visibleEntries.map((entry) => (
              <button
                key={entry.id}
                type="button"
                role="option"
                aria-selected={entry.id === value}
                className={`tag-lab-model-picker__option${entry.id === value ? ' tag-lab-model-picker__option--selected' : ''}`}
                onClick={() => {
                  onChange(entry.id)
                  setOpen(false)
                }}
              >
                <ModelRow entry={entry} prices={prices} ratings={ratings} stars={stars} allCosts={allCosts} />
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
