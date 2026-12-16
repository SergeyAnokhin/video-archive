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

export function starsFor(entry: ProviderEntry, stars: ModelStar[]): number | undefined {
  return entry.vision_model
    ? stars.find((row) => row.provider_type === entry.provider_type && row.model_name === entry.vision_model)?.stars
    : undefined
}

// Personal rating first (most stars on top, unrated last); the incoming order
// -- the entries' fallback priority -- is kept inside each group.
export function sortByStars(entries: ProviderEntry[], stars: ModelStar[]): ProviderEntry[] {
  return entries
    .map((entry, index) => ({ entry, index, stars: starsFor(entry, stars) ?? 0 }))
    .sort((a, b) => b.stars - a.stars || a.index - b.index)
    .map((item) => item.entry)
}
