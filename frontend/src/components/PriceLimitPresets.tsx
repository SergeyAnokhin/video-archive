import { useTranslation } from 'react-i18next'
import { PRICE_PRESETS } from '../utils/modelMeters'
import './PriceLimitPresets.css'

const TIER_KEYS = ['cheap', 'middle', 'smart'] as const

interface PriceLimitPresetsProps {
  value: number | null
  onChange: (limit: number | null) => void
}

// Three one-tap "input price up to $X per 1M tokens" buttons shared by every
// model list (Tag Lab picker, Tag tuning, Settings); a second tap on the lit
// one lifts the limit again.
export function PriceLimitPresets({ value, onChange }: PriceLimitPresetsProps) {
  const { t } = useTranslation()
  return (
    <span className="price-presets" role="group" aria-label={t('priceTiers.label')}>
      {PRICE_PRESETS.map((limit, index) => (
        <button
          key={limit}
          type="button"
          className="price-presets__button"
          aria-pressed={value === limit}
          title={t(`priceTiers.${TIER_KEYS[index]}`, { limit })}
          onClick={() => onChange(value === limit ? null : limit)}
        >
          ≤ ${limit}
        </button>
      ))}
    </span>
  )
}
