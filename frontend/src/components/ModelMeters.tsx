import { Star } from 'lucide-react'
import { useTranslation } from 'react-i18next'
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

interface MiniMeterProps {
  icon: string
  // 0..1
  fill: number
  tone: 'good' | 'neutral'
  title: string
}

// Small horizontal bar standing in for a percentage (user request -- read
// quality at a glance instead of reading digits; exact number is the tooltip).
export function MiniMeter({ icon, fill, tone, title }: MiniMeterProps) {
  return (
    <span className="mini-meter" title={title}>
      <span className="mini-meter__icon">{icon}</span>
      <span className="mini-meter__track">
        <span
          className={`mini-meter__fill mini-meter__fill--${tone}`}
          style={{ width: `${Math.round(Math.min(1, Math.max(0, fill)) * 100)}%` }}
        />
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
