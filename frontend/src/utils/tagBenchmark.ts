import type {
  ModelPricing,
  ModelStar,
  ModelStats,
  ProviderEntry,
  TagBenchmarkEstimate,
  TagBenchmarkResult,
} from '../types/api'
import { blendedPrice, filterPickerEntries, modelKey, priceFor, sortByStars, starsFor } from './modelMeters'

// Tag tuning (user request): pure helpers behind `TagBenchmarkModal` -- which
// models are listed, what the run is expected to cost, and how the results
// are ordered.

export interface ModelFilters {
  minStars: number
  // Input $/1M-token price ceiling as typed; '' = no limit.
  maxPrice: string
  query: string
  provider: string // '' = every provider
}

export const EMPTY_MODEL_FILTERS: ModelFilters = { minStars: 0, maxPrice: '', query: '', provider: '' }

// Whatever came back from localStorage -> a valid filter set.
export function sanitizeModelFilters(raw: unknown): ModelFilters {
  const value = (raw ?? {}) as Partial<Record<keyof ModelFilters, unknown>>
  const minStars = typeof value.minStars === 'number' ? Math.round(value.minStars) : 0
  return {
    minStars: minStars >= 0 && minStars <= 5 ? minStars : 0,
    maxPrice: typeof value.maxPrice === 'string' ? value.maxPrice : '',
    query: typeof value.query === 'string' ? value.query : '',
    provider: typeof value.provider === 'string' ? value.provider : '',
  }
}

export function hasActiveModelFilters(filters: ModelFilters): boolean {
  return (
    filters.minStars > 0 ||
    !Number.isNaN(Number.parseFloat(filters.maxPrice)) ||
    filters.query.trim() !== '' ||
    filters.provider !== ''
  )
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
  const candidates = uniqueModels(entries).filter(
    // "Any" (0) keeps even the models marked bad (-1); a minimum of 1+ drops them.
    (entry) => !removed.has(entry.id) && (filters.minStars === 0 || (starsFor(entry, stars) ?? 0) >= filters.minStars),
  )
  // Same search / provider / price rules as the Tag Lab picker.
  const kept = filterPickerEntries(candidates, prices, {
    query: filters.query,
    provider: filters.provider,
    maxInputPrice: Number.isNaN(maxPrice) ? null : maxPrice,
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

// Sortable columns of the model list (user request): the model name, the
// one-glance quality score, personal stars, price per 1M tokens, the cost of
// one request and the match from the run (or from past runs before it).
export type SortKey = 'name' | 'quality' | 'stars' | 'price' | 'cost' | 'match'
export type SortDirection = 'asc' | 'desc'
export interface SortState {
  key: SortKey
  dir: SortDirection
}

// A first click shows the "best" end of a column on top: best quality / most
// stars / best match first, cheapest first, A-Z.
const FIRST_DIRECTION: Record<SortKey, SortDirection> = {
  name: 'asc',
  quality: 'desc',
  stars: 'desc',
  price: 'asc',
  cost: 'asc',
  match: 'desc',
}

// Header click: a new column starts at its first direction, the same column
// flips, a third click drops the sort (back to the default order).
export function nextSort(current: SortState | null, key: SortKey): SortState | null {
  const first = FIRST_DIRECTION[key]
  if (!current || current.key !== key) return { key, dir: first }
  if (current.dir === first) return { key, dir: first === 'asc' ? 'desc' : 'asc' }
  return null
}

export interface SortContext {
  prices: ModelPricing[]
  stars: ModelStar[]
  ratings: ModelStats[]
  estimate: TagBenchmarkEstimate | null
  rows: Record<string, BenchmarkRow>
}

// What the row shows in a column, as a sortable value; null = nothing shown
// (always sorted last, whichever the direction).
export function sortValue(entry: ProviderEntry, key: SortKey, ctx: SortContext): number | string | null {
  const price = priceFor(entry, ctx.prices)
  const row = ctx.rows[entry.id]
  const result = row?.status === 'done' ? row.result : null
  switch (key) {
    case 'name':
      return `${entry.provider_type}/${entry.vision_model ?? ''}`.toLowerCase()
    case 'quality':
      return (
        ctx.ratings.find(
          (item) => modelKey(item.provider_type, item.model_name) === modelKey(entry.provider_type, entry.vision_model),
        )?.quality.score ?? null
      )
    case 'stars':
      return starsFor(entry, ctx.stars) ?? 0
    case 'price':
      return blendedPrice(price)
    case 'cost':
      return result?.cost_usd ?? (ctx.estimate ? estimateCost(ctx.estimate, price) : null)
    case 'match':
      if (result) return result.f1
      if (row) return null
      return (
        ctx.ratings.find(
          (item) => modelKey(item.provider_type, item.model_name) === modelKey(entry.provider_type, entry.vision_model),
        )?.bench_f1 ?? null
      )
  }
}

// Models of the current list that have no row yet -- never asked in this window
// (e.g. they joined the list when a filter was loosened after a run).
export function notRunModels(models: ProviderEntry[], rows: Record<string, BenchmarkRow>): ProviderEntry[] {
  return models.filter((entry) => !rows[entry.id])
}

// Models of the current list whose last answer was an error.
export function failedModels(models: ProviderEntry[], rows: Record<string, BenchmarkRow>): ProviderEntry[] {
  return models.filter((entry) => rows[entry.id]?.status === 'error')
}

export function sortModels(models: ProviderEntry[], sort: SortState, ctx: SortContext): ProviderEntry[] {
  const sign = sort.dir === 'asc' ? 1 : -1
  return models
    .map((entry) => ({ entry, value: sortValue(entry, sort.key, ctx) }))
    .sort((a, b) => {
      if (a.value == null || b.value == null) return a.value == null ? (b.value == null ? 0 : 1) : -1
      const order = typeof a.value === 'string' ? a.value.localeCompare(b.value as string) : a.value - (b.value as number)
      return order * sign
    })
    .map((item) => item.entry)
}
