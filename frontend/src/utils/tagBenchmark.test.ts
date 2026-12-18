import { describe, expect, it } from 'vitest'
import type { ModelPricing, ModelStar, ProviderEntry, TagBenchmarkResult } from '../types/api'
import {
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
  type ModelFilters,
  type SortContext,
} from './tagBenchmark'

function entry(id: string, model: string | null, provider: ProviderEntry['provider_type'] = 'openrouter'): ProviderEntry {
  return {
    id, provider_type: provider, display_name: `${provider}/${model}`, enabled: true, vision_model: model,
    text_model: null, batch_enabled: false, notes: null, sort_order: 0, has_api_key: true, key_suffix: null,
    created_at: '', updated_at: '',
  }
}

function price(model: string, input: number, output: number): ModelPricing {
  return { provider_type: 'openrouter', model_name: model, input_per_million: input, output_per_million: output, source: 'manual' } as ModelPricing
}

const none: ModelFilters = { minStars: 0, maxPrice: '', query: '', provider: '' }

describe('remembered model filters', () => {
  it('repairs a stored value of the wrong shape and tells when any filter is on', () => {
    expect(sanitizeModelFilters({ minStars: 9, maxPrice: 3, query: 'x' })).toEqual({ minStars: 0, maxPrice: '', query: 'x', provider: '' })
    expect(sanitizeModelFilters(undefined)).toEqual(none)
    expect(hasActiveModelFilters(none)).toBe(false)
    expect(hasActiveModelFilters({ ...none, maxPrice: '0.5' })).toBe(true)
    expect(hasActiveModelFilters({ ...none, provider: 'gemini' })).toBe(true)
  })
})

describe('tag benchmark helpers', () => {
  it('lists each model once and skips entries without a model', () => {
    const models = uniqueModels([entry('a', 'm1'), entry('b', 'm1'), entry('c', null), entry('d', 'm2')])
    expect(models.map((m) => m.id)).toEqual(['a', 'd'])
  })

  it('filters by stars, price and text, never hides an unpriced model, and drops removed ones', () => {
    const entries = [entry('a', 'cheap'), entry('b', 'pricey'), entry('c', 'unpriced'), entry('d', 'gone')]
    const prices = [price('cheap', 0.1, 0.4), price('pricey', 10, 40), price('gone', 0.1, 0.4)]
    const stars: ModelStar[] = [
      { provider_type: 'openrouter', model_name: 'cheap', stars: 4 },
      { provider_type: 'openrouter', model_name: 'pricey', stars: 2 },
      { provider_type: 'openrouter', model_name: 'unpriced', stars: -1 }, // marked bad
    ]
    const ids = (filters: typeof none, removed: string[] = []) =>
      selectModels(entries, prices, stars, new Set(removed), filters).map((m) => m.id)

    expect(ids(none, ['d'])).toEqual(['a', 'b', 'c'])
    expect(ids({ ...none, maxPrice: '5' }, ['d'])).toEqual(['a', 'c'])
    expect(ids({ ...none, minStars: 3 }, ['d'])).toEqual(['a'])
    expect(ids({ ...none, minStars: 1 }, ['d'])).toEqual(['a', 'b']) // "any" keeps the bad one, 1+ drops it
    expect(ids({ ...none, query: 'PRICEY' }, ['d'])).toEqual(['b'])
    expect(ids({ ...none, query: 'openrouter unpriced' }, ['d'])).toEqual(['c'])
    expect(ids({ ...none, provider: 'gemini' }, ['d'])).toEqual([])
  })

  it('prices a call from the estimate and counts unpriced models separately', () => {
    const estimate = { images: [], prompt: '', image_count: 1, prompt_chars: 100, tokens_in: 2000, tokens_out: 50 }
    expect(estimateCost(estimate, price('m', 1, 4))).toBeCloseTo(0.0022)
    expect(estimateCost(estimate, undefined)).toBeNull()

    const summary = summarizeCost(estimate, [entry('a', 'm1'), entry('b', 'm2')], [price('m1', 1, 4)])
    expect(summary?.total).toBeCloseTo(0.0022)
    expect(summary?.unpriced).toBe(1)
    expect(summarizeCost(null, [entry('a', 'm1')], [])).toBeNull()
  })

  it('puts the closest match first and keeps unfinished models below, in order', () => {
    const result = (f1: number, precision: number): TagBenchmarkResult => ({
      provider_type: 'openrouter', model_name: 'x', threshold: 50, precision, recall: f1, f1,
      matched: [], extra: [], missed: [], tokens_in: null, tokens_out: null, cost_usd: null,
      duration_ms: 0, raw_response: null, raw_full_response: null,
    })
    const models = [entry('a', 'a'), entry('b', 'b'), entry('c', 'c'), entry('d', 'd')]
    const rows: Record<string, BenchmarkRow> = {
      a: { status: 'running' },
      b: { status: 'done', result: result(0.5, 0.4) },
      c: { status: 'done', result: result(0.5, 0.9) },
      d: { status: 'error', message: 'x' },
    }
    expect(orderByMatch(models, rows).map((m) => m.id)).toEqual(['c', 'b', 'a', 'd'])
  })

  describe('sorting', () => {
    const entries = [entry('a', 'beta'), entry('b', 'alpha'), entry('c', 'gamma')]
    const ctx: SortContext = {
      prices: [price('beta', 1, 4), price('alpha', 10, 40)], // gamma: no price
      stars: [{ provider_type: 'openrouter', model_name: 'gamma', stars: 5 }],
      ratings: [
        { provider_type: 'openrouter', model_name: 'beta', quality: { score: 80 }, bench_f1: 0.4 },
        { provider_type: 'openrouter', model_name: 'alpha', quality: { score: 60 }, bench_f1: null },
      ] as never,
      estimate: null,
      rows: {},
    }
    const ids = (key: Parameters<typeof nextSort>[1], dir: 'asc' | 'desc') =>
      sortModels(entries, { key, dir }, ctx).map((m) => m.id)

    it('cycles a header click: best end first, reversed, then reset', () => {
      const first = nextSort(null, 'quality')
      expect(first).toEqual({ key: 'quality', dir: 'desc' })
      const second = nextSort(first, 'quality')
      expect(second).toEqual({ key: 'quality', dir: 'asc' })
      expect(nextSort(second, 'quality')).toBeNull()
      expect(nextSort(second, 'price')).toEqual({ key: 'price', dir: 'asc' })
    })

    it('orders by name, quality, stars and price, keeping value-less models last in both directions', () => {
      expect(ids('name', 'asc')).toEqual(['b', 'a', 'c'])
      expect(ids('name', 'desc')).toEqual(['c', 'a', 'b'])
      expect(ids('quality', 'desc')).toEqual(['a', 'b', 'c'])
      expect(ids('quality', 'asc')).toEqual(['b', 'a', 'c'])
      expect(ids('stars', 'desc')).toEqual(['c', 'a', 'b'])
      expect(ids('price', 'asc')).toEqual(['a', 'b', 'c'])
      expect(ids('price', 'desc')).toEqual(['b', 'a', 'c'])
    })

    it('sorts by the request cost: the actual one once a model has run, the estimate before', () => {
      const withRun: SortContext = {
        ...ctx,
        estimate: { tokens_in: 1_000_000, tokens_out: 0 } as never,
        rows: {
          c: { status: 'done', result: { cost_usd: 0.5, f1: 0.9 } as TagBenchmarkResult },
        },
      }
      // beta: $1 est, alpha: $10 est, gamma (unpriced) ran for $0.5 actual.
      expect(sortModels(entries, { key: 'cost', dir: 'asc' }, withRun).map((m) => m.id)).toEqual(['c', 'a', 'b'])
      expect(sortModels(entries, { key: 'match', dir: 'desc' }, withRun).map((m) => m.id)).toEqual(['c', 'a', 'b'])
    })
  })
})

describe('partial runs', () => {
  const models = [entry('a', 'm-a'), entry('b', 'm-b'), entry('c', 'm-c'), entry('d', 'm-d')]
  const rows: Record<string, BenchmarkRow> = {
    a: { status: 'error', message: 'timeout', raw_response: null, raw_full_response: null } as BenchmarkRow,
    b: { status: 'running' },
    // c was never asked; d errored but is outside the current list below.
    d: { status: 'error', message: 'x', raw_response: null, raw_full_response: null } as BenchmarkRow,
  }

  it('picks the models of the current list that were never asked, or whose answer was an error', () => {
    const current = models.slice(0, 3)
    expect(notRunModels(current, rows).map((m) => m.id)).toEqual(['c'])
    expect(failedModels(current, rows).map((m) => m.id)).toEqual(['a'])
    expect(notRunModels(current, {}).map((m) => m.id)).toEqual(['a', 'b', 'c'])
  })
})
