import type { ModelPricing, ModelStar, ProviderEntry } from '../types/api'

// Tag Lab sends images (a big prompt) and gets a short tag list back, so the
// input rate weighs far more than the output rate in a typical call. 4:1 is
// an estimate, only used to rank models against each other on the price bar.
const INPUT_WEIGHT = 0.8
const OUTPUT_WEIGHT = 0.2

export function modelKey(providerType: string, modelName: string | null): string {
  return `${providerType}:${modelName ?? ''}`
}

export function blendedPrice(price: Pick<ModelPricing, 'input_per_million' | 'output_per_million'> | undefined): number | null {
  if (!price || price.input_per_million == null || price.output_per_million == null) return null
  const value = price.input_per_million * INPUT_WEIGHT + price.output_per_million * OUTPUT_WEIGHT
  return value > 0 ? value : null
}

// Logarithmic 0..1 fill so cheap models stay distinguishable from each other:
// the cheapest of `all` is empty, the most expensive full. A single distinct
// price (nothing to compare against) reads as full.
export function priceFill(value: number, all: number[]): number {
  const min = Math.min(...all)
  const max = Math.max(...all)
  if (!(max > min)) return 1
  return (Math.log(value) - Math.log(min)) / (Math.log(max) - Math.log(min))
}

export function priceFor(entry: ProviderEntry, prices: ModelPricing[]): ModelPricing | undefined {
  return entry.vision_model
    ? prices.find((row) => row.provider_type === entry.provider_type && row.model_name === entry.vision_model)
    : undefined
}

// The stored value of the manual "bad model" mark (backend `BAD_RATING`); sorts
// below unrated (0).
export const BAD_RATING = -1

export function starsFor(entry: ProviderEntry, stars: ModelStar[]): number | undefined {
  return entry.vision_model
    ? stars.find((row) => row.provider_type === entry.provider_type && row.model_name === entry.vision_model)?.stars
    : undefined
}

// How many entries are surplus because their provider + model is listed more
// than once (0 = no duplicates, so Settings shows no clean-up button).
export function countDuplicateEntries(entries: Pick<ProviderEntry, 'provider_type' | 'vision_model'>[]): number {
  const seen = new Set<string>()
  let extra = 0
  for (const entry of entries) {
    if (!entry.vision_model) continue
    const key = modelKey(entry.provider_type, entry.vision_model)
    if (seen.has(key)) extra += 1
    else seen.add(key)
  }
  return extra
}

// Model-picker search & filters (user request: the list outgrew a plain scroll).
export interface PickerFilters {
  query: string
  provider: string // '' = every provider
  maxInputPrice: number | null // $ per 1M input tokens; null = no limit
}

export const EMPTY_PICKER_FILTERS: PickerFilters = { query: '', provider: '', maxInputPrice: null }

// Whatever came back from localStorage -> a valid filter set.
export function sanitizePickerFilters(raw: unknown): PickerFilters {
  const value = (raw ?? {}) as Partial<Record<keyof PickerFilters, unknown>>
  return {
    query: typeof value.query === 'string' ? value.query : '',
    provider: typeof value.provider === 'string' ? value.provider : '',
    maxInputPrice:
      typeof value.maxInputPrice === 'number' && Number.isFinite(value.maxInputPrice) && value.maxInputPrice > 0
        ? value.maxInputPrice
        : null,
  }
}

// Every whitespace-separated word must appear in the name, provider or model id,
// so "gemini flash" finds "google/gemini-2.5-flash". A model with no known price
// is never hidden by the price limit (same as the Tag tuning window).
export function filterPickerEntries(entries: ProviderEntry[], prices: ModelPricing[], filters: PickerFilters): ProviderEntry[] {
  const words = filters.query.toLowerCase().split(/\s+/).filter(Boolean)
  return entries.filter((entry) => {
    if (filters.provider && entry.provider_type !== filters.provider) return false
    if (filters.maxInputPrice != null) {
      const input = priceFor(entry, prices)?.input_per_million
      if (input != null && input > filters.maxInputPrice) return false
    }
    if (words.length === 0) return true
    const haystack = `${entry.display_name} ${entry.provider_type} ${entry.vision_model ?? ''}`.toLowerCase()
    return words.every((word) => haystack.includes(word))
  })
}

// Logarithmic price-limit slider: position 0..PRICE_SLIDER_STEPS-1 maps onto the
// listed models' own input-price range, the last position means "no limit".
export const PRICE_SLIDER_STEPS = 100

export interface PriceRange {
  min: number
  max: number
}

// null when fewer than two distinct positive input prices exist (nothing to slide over).
export function inputPriceRange(entries: ProviderEntry[], prices: ModelPricing[]): PriceRange | null {
  const values = entries
    .map((entry) => priceFor(entry, prices)?.input_per_million)
    .filter((value): value is number => value != null && value > 0)
  if (values.length === 0) return null
  const min = Math.min(...values)
  const max = Math.max(...values)
  return max > min ? { min, max } : null
}

// One-tap input-price caps ($ per 1M tokens) for the model lists: pennies /
// middle / "properly smart". Picked against the user's own catalog (49 priced
// models: 23 cost <= $0.15, 39 <= $0.5, all <= $2 -- the $1.25-2 band holds the
// flagships), so each step adds a visible chunk of models.
export const PRICE_PRESETS = [0.15, 0.5, 2] as const

// Inverse of priceFromSlider (nearest position); null = the "no limit" end.
export function sliderPositionFor(price: number | null, range: PriceRange): number {
  if (price == null) return PRICE_SLIDER_STEPS
  const fraction = Math.log(price / range.min) / Math.log(range.max / range.min)
  return Math.min(PRICE_SLIDER_STEPS - 1, Math.max(0, Math.round(fraction * PRICE_SLIDER_STEPS)))
}

// Rounded up to 2 significant digits so the limit reads "$0.33", yet is never
// below the price of the model it was dragged to.
export function priceFromSlider(position: number, range: PriceRange): number | null {
  if (position >= PRICE_SLIDER_STEPS) return null
  const raw = range.min * (range.max / range.min) ** (position / PRICE_SLIDER_STEPS)
  const step = 10 ** (Math.floor(Math.log10(raw)) - 1)
  return Number((Math.ceil(raw / step - 1e-9) * step).toPrecision(2))
}

// A custom display name that only restates the model id ("Gemini 2.5 Flash" next
// to google/gemini-2.5-flash) adds nothing -- the picker then shows the pair alone.
export function isRedundantName(entry: Pick<ProviderEntry, 'display_name' | 'provider_type' | 'vision_model'>): boolean {
  const normalize = (value: string) => value.toLowerCase().replace(/[^\p{L}\p{N}]/gu, '')
  const name = normalize(entry.display_name)
  if (!name) return true
  const model = normalize((entry.vision_model ?? '').split('/').pop() ?? '')
  return name === normalize(`${entry.provider_type}${entry.vision_model ?? ''}`) || (model !== '' && (name.includes(model) || model.includes(name)))
}

// Personal rating first (most stars on top, unrated last); the incoming order
// -- the entries' fallback priority -- is kept inside each group.
export function sortByStars(entries: ProviderEntry[], stars: ModelStar[]): ProviderEntry[] {
  return entries
    .map((entry, index) => ({ entry, index, stars: starsFor(entry, stars) ?? 0 }))
    .sort((a, b) => b.stars - a.stars || a.index - b.index)
    .map((item) => item.entry)
}
