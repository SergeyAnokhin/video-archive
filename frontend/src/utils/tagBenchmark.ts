import type { ModelPricing, ModelStar, ProviderEntry, TagBenchmarkEstimate, TagBenchmarkResult } from '../types/api'
import { blendedPrice, modelKey, priceFor, sortByStars, starsFor } from './modelMeters'

// Tag tuning (user request): pure helpers behind `TagBenchmarkModal` -- which
// models are listed, what the run is expected to cost, and how the results
// are ordered.

export interface ModelFilters {
  minStars: number
  // Blended $/1M-token price ceiling as typed; '' = no limit.
  maxPrice: string
  query: string
}

// One entry per model: several provider entries can share a model (they share
// its statistics too), and benchmarking it twice would only pay twice.
export function uniqueModels(entries: ProviderEntry[]): ProviderEntry[] {
  const seen = new Set<string>()
  return entries.filter((entry) => {
    const key = modelKey(entry.provider_type, entry.vision_model)
    if (!entry.vision_model || seen.has(key)) return false
    seen.add(key)
    return true
  })
}

// Entries to benchmark: models the user did not remove, passing the star /
// price / text filters, best-rated first. A model whose price is unknown is
// never hidden by the price limit -- hiding it would look like it is free.
export function selectModels(
  entries: ProviderEntry[],
  prices: ModelPricing[],
  stars: ModelStar[],
  removed: ReadonlySet<string>,
  filters: ModelFilters,
): ProviderEntry[] {
  const maxPrice = Number.parseFloat(filters.maxPrice)
  const query = filters.query.trim().toLowerCase()
  const kept = uniqueModels(entries).filter((entry) => {
    if (removed.has(entry.id)) return false
    if ((starsFor(entry, stars) ?? 0) < filters.minStars) return false
    if (!Number.isNaN(maxPrice)) {
      const price = blendedPrice(priceFor(entry, prices))
      if (price != null && price > maxPrice) return false
    }
    if (query) {
      const haystack = `${entry.display_name} ${entry.provider_type} ${entry.vision_model ?? ''}`.toLowerCase()
      if (!haystack.includes(query)) return false
    }
    return true
  })
  return sortByStars(kept, stars)
}

// Expected cost of one call; null when the model has no price on file.
export function estimateCost(estimate: TagBenchmarkEstimate, price: ModelPricing | undefined): number | null {
  if (!price || price.input_per_million == null || price.output_per_million == null) return null
  return (
    (estimate.tokens_in * price.input_per_million + estimate.tokens_out * price.output_per_million) / 1_000_000
  )
}

export interface CostSummary {
  total: number
  // Models that could not be priced, so the total is a lower bound.
  unpriced: number
}

export function summarizeCost(
  estimate: TagBenchmarkEstimate | null,
  models: ProviderEntry[],
  prices: ModelPricing[],
): CostSummary | null {
  if (!estimate) return null
  let total = 0
  let unpriced = 0
  for (const entry of models) {
    const cost = estimateCost(estimate, priceFor(entry, prices))
    if (cost == null) unpriced += 1
    else total += cost
  }
  return { total, unpriced }
}

export type BenchmarkRow =
  | { status: 'pending' }
  | { status: 'running' }
  | { status: 'done'; result: TagBenchmarkResult }
  // `raw*`: whatever the provider did send back before the failure (a safety
  // block, a refusal, malformed text), so the reason can be read.
  | { status: 'error'; message: string; raw_response?: string | null; raw_full_response?: unknown }

// Finished models first, the closest match to the hand-picked tags on top
// (F1, then precision so a model that suggests less noise wins a tie);
// everything not finished keeps its incoming order below them.
export function orderByMatch(models: ProviderEntry[], rows: Record<string, BenchmarkRow>): ProviderEntry[] {
  const done = (entry: ProviderEntry) => {
    const row = rows[entry.id]
    return row?.status === 'done' ? row.result : null
  }
  const finished = models
    .filter((entry) => done(entry) != null)
    .sort((a, b) => {
      const left = done(a) as TagBenchmarkResult
      const right = done(b) as TagBenchmarkResult
      return right.f1 - left.f1 || right.precision - left.precision
    })
  return [...finished, ...models.filter((entry) => done(entry) == null)]
}
