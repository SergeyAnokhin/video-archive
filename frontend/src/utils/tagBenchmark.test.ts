import { describe, expect, it } from 'vitest'
import type { ModelPricing, ModelStar, ProviderEntry, TagBenchmarkResult } from '../types/api'
import { estimateCost, orderByMatch, selectModels, summarizeCost, uniqueModels, type BenchmarkRow } from './tagBenchmark'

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

const none = { minStars: 0, maxPrice: '', query: '' }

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
    ]
    const ids = (filters: typeof none, removed: string[] = []) =>
      selectModels(entries, prices, stars, new Set(removed), filters).map((m) => m.id)

    expect(ids(none, ['d'])).toEqual(['a', 'b', 'c'])
    expect(ids({ ...none, maxPrice: '5' }, ['d'])).toEqual(['a', 'c'])
    expect(ids({ ...none, minStars: 3 }, ['d'])).toEqual(['a'])
    expect(ids({ ...none, query: 'PRICEY' }, ['d'])).toEqual(['b'])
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
})
