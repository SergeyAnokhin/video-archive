import { Star } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { ModelQuality } from '../types/api'
import './ModelMeters.css'

interface StarRatingProps {
  value: number | undefined
  // Omitted -> read-only (used inside the picker's option buttons).
  onChange?: (stars: number | null) => void
  size?: number
}

// Five stars. Clicking the star that is already the current value clears the
// rating, same toggle-off behaviour as the tag like/dislike buttons.
export function StarRating({ value, onChange, size = 12 }: StarRatingProps) {
  const { t } = useTranslation()
  const stars = [1, 2, 3, 4, 5]
  return (
    <span
      className={`star-rating${onChange ? ' star-rating--editable' : ''}`}
      title={value ? t('modelRating.stars', { count: value }) : t('modelRating.unrated')}
      role={onChange ? 'radiogroup' : undefined}
    >
      {stars.map((star) => {
        const icon = <Star size={size} className={star <= (value ?? 0) ? 'star-rating__star--on' : 'star-rating__star'} />
        return onChange ? (
          <button
            key={star}
            type="button"
            role="radio"
            aria-checked={value === star}
            aria-label={t('modelRating.stars', { count: star })}
            className="star-rating__btn"
            onClick={() => onChange(value === star ? null : star)}
          >
            {icon}
          </button>
        ) : (
          <span key={star}>{icon}</span>
        )
      })}
    </span>
  )
}

interface QualityBadgeProps {
  quality: ModelQuality | undefined
  // Average F1 (0..1) of the tag-tuning benchmark, for the tooltip only.
  benchF1: number | null | undefined
}

// The one-glance quality indicator (user request, replaces the separate like /
// unchanged / edited meters): a dot coloured by the score plus 1-3 bars for how
// many attempts the score rests on. Empty ring = no data yet. The breakdown is
// the tooltip.
export function QualityBadge({ quality, benchF1 }: QualityBadgeProps) {
  const { t } = useTranslation()
  const level = quality?.level ?? 'none'
  const confidence = quality?.confidence ?? 0
  let title = t('tagLab.qualityNone')
  if (quality && quality.score != null) {
    const lines = [
      t('tagLab.qualityHeader', {
        score: quality.score,
        confidence: t(`tagLab.qualityConfidence${confidence}`),
        attempts: quality.attempts,
      }),
      t('tagLab.qualityPrecision', {
        percent: quality.precision,
        kept: quality.tags_kept,
        removed: quality.tags_removed,
      }),
      t('tagLab.qualityRecall', { percent: quality.recall, added: quality.tags_added }),
    ]
    if (quality.bench_files > 0 && benchF1 != null) {
      lines.push(t('tagLab.qualityBench', { count: quality.bench_files, f1: Math.round(benchF1 * 100) }))
    }
    if (quality.ignored_runs > 0 || quality.legacy_skipped > 0) {
      lines.push(t('tagLab.qualitySkipped', { ignored: quality.ignored_runs, legacy: quality.legacy_skipped }))
    }
    title = lines.join('\n')
  }
  return (
    <span className="quality-badge" title={title}>
      <span className={`quality-badge__dot quality-badge__dot--${level}`} />
      <span className="quality-badge__bars">
        {[1, 2, 3].map((bar) => (
          <span key={bar} className={`quality-badge__bar${bar <= confidence ? ' quality-badge__bar--on' : ''}`} />
        ))}
      </span>
    </span>
  )
}

export const PRICE_BATTERY_WIDTH_PX = 40

// Lying battery: the fill width is the log-scaled relative price.
export function PriceBattery({ fill, title }: { fill: number; title: string }) {
  return (
    <span className="price-battery" title={title} style={{ width: PRICE_BATTERY_WIDTH_PX }}>
      <span className="price-battery__body">
        <span className="price-battery__fill" style={{ width: `${Math.round(Math.min(1, Math.max(0, fill)) * 100)}%` }} />
      </span>
      <span className="price-battery__nub" />
    </span>
  )
}
