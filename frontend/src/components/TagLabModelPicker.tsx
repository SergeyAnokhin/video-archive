import { ChevronDown } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { ModelPricing, ModelStar, ModelStats, ProviderEntry } from '../types/api'
import { blendedPrice, modelKey, priceFill, priceFor, sortByStars, starsFor } from '../utils/modelMeters'
import { ModelLink } from './ModelLink'
import { PriceBattery, QualityBadge, StarRating } from './ModelMeters'

interface TagLabModelPickerProps {
  entries: ProviderEntry[]
  prices: ModelPricing[]
  ratings: ModelStats[]
  stars: ModelStar[]
  value: string
  onChange: (id: string) => void
  disabled: boolean
}

function defaultLabelFor(entry: ProviderEntry): string {
  return `${entry.provider_type}/${entry.vision_model ?? '?'}`
}

function statsFor(entry: ProviderEntry, ratings: ModelStats[]): ModelStats | undefined {
  return entry.vision_model
    ? ratings.find((row) => modelKey(row.provider_type, row.model_name) === modelKey(entry.provider_type, entry.vision_model))
    : undefined
}

// Row content shared between the closed toggle and each open-list option.
// A fixed-column grid (user request -- everything one above the other down
// the list): quality badge | name | personal stars | $in/$out | price battery.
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
  const hasCustomName = entry.display_name !== defaultLabelFor(entry)
  const price = priceFor(entry, prices)
  const stats = statsFor(entry, ratings)
  const cost = blendedPrice(price)
  return (
    <span className="tag-lab-model-picker__row">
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
        onClick={() => setOpen((current) => !current)}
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
          role="listbox"
          style={{
            top: listPosition.top,
            left: listPosition.left,
            width: listPosition.width,
            maxHeight: listPosition.maxHeight,
          }}
        >
          {sortedEntries.map((entry) => (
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
      )}
    </div>
  )
}
