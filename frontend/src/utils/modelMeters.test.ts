import { describe, expect, it } from 'vitest'
import type { ModelPricing, ModelStar, ProviderEntry } from '../types/api'
import {
  blendedPrice,
  filterPickerEntries,
  countDuplicateEntries,
  inputPriceRange,
  isRedundantName,
  sanitizePickerFilters,
  PRICE_SLIDER_STEPS,
  priceFill,
  priceFromSlider,
  sliderPositionFor,
  sortByStars,
  type PickerFilters,
} from './modelMeters'

function entry(id: string, model: string | null): ProviderEntry {
  return { id, provider_type: 'gemini', vision_model: model } as ProviderEntry
}

describe('blendedPrice', () => {
  it('weights input 4:1 over output', () => {
    const price = { input_per_million: 1, output_per_million: 6 } as ModelPricing
    expect(blendedPrice(price)).toBeCloseTo(0.8 + 1.2)
  })

  it('is null without a complete price', () => {
    expect(blendedPrice(undefined)).toBeNull()
    expect(blendedPrice({ input_per_million: 1, output_per_million: null } as ModelPricing)).toBeNull()
  })
})

describe('priceFill', () => {
  const all = [0.1, 1, 10]

  it('maps cheapest to empty and priciest to full, logarithmically', () => {
    expect(priceFill(0.1, all)).toBeCloseTo(0)
    expect(priceFill(1, all)).toBeCloseTo(0.5)
    expect(priceFill(10, all)).toBeCloseTo(1)
  })

  it('reads a lone price as full', () => {
    expect(priceFill(2, [2])).toBe(1)
  })
})

describe('sortByStars', () => {
  it('puts higher ratings first and keeps priority order within a group', () => {
    const entries = [entry('a', 'm-a'), entry('b', 'm-b'), entry('c', 'm-c'), entry('d', null)]
    const stars: ModelStar[] = [
      { provider_type: 'gemini', model_name: 'm-b', stars: 3 },
      { provider_type: 'gemini', model_name: 'm-c', stars: 5 },
    ]
    expect(sortByStars(entries, stars).map((e) => e.id)).toEqual(['c', 'b', 'a', 'd'])
  })
})

function named(id: string, provider: string, model: string, displayName = `${provider}/${model}`): ProviderEntry {
  return { id, provider_type: provider, vision_model: model, display_name: displayName } as ProviderEntry
}

function priced(provider: string, model: string, input: number | null): ModelPricing {
  return { provider_type: provider, model_name: model, input_per_million: input, output_per_million: 1 } as ModelPricing
}

describe('filterPickerEntries', () => {
  const entries = [
    named('a', 'gemini', 'gemini-2.5-flash'),
    named('b', 'openrouter', 'google/gemini-2.5-pro'),
    named('c', 'openrouter', 'qwen/qwen-vl', 'Cheap Qwen'),
    named('d', 'mistral', 'pixtral'),
  ]
  const prices = [priced('gemini', 'gemini-2.5-flash', 0.3), priced('openrouter', 'google/gemini-2.5-pro', 1.25), priced('openrouter', 'qwen/qwen-vl', 0.05)]
  const none: PickerFilters = { query: '', provider: '', maxInputPrice: null }
  const ids = (filters: Partial<PickerFilters>) => filterPickerEntries(entries, prices, { ...none, ...filters }).map((e) => e.id)

  it('keeps everything without filters', () => {
    expect(ids({})).toEqual(['a', 'b', 'c', 'd'])
  })

  it('needs every typed word to match the name, provider or model id, in any order', () => {
    expect(ids({ query: 'gemini' })).toEqual(['a', 'b'])
    expect(ids({ query: 'FLASH gemini' })).toEqual(['a'])
    expect(ids({ query: 'cheap' })).toEqual(['c'])
  })

  it('filters by provider', () => {
    expect(ids({ provider: 'openrouter' })).toEqual(['b', 'c'])
  })

  it('hides models above the input-price limit but not models without a price', () => {
    expect(ids({ maxInputPrice: 0.3 })).toEqual(['a', 'c', 'd'])
  })
})

describe('price-limit slider', () => {
  const entries = [named('a', 'x', 'm1'), named('b', 'x', 'm2'), named('c', 'x', 'm3'), named('d', 'x', 'free')]
  const prices = [priced('x', 'm1', 0.1), priced('x', 'm2', 10), priced('x', 'm3', 1), priced('x', 'free', 0)]

  it('spans the positive input prices of the listed models', () => {
    expect(inputPriceRange(entries, prices)).toEqual({ min: 0.1, max: 10 })
  })

  it('has no range when there is nothing to slide over', () => {
    expect(inputPriceRange(entries, [priced('x', 'm1', 2), priced('x', 'm2', 2)])).toBeNull()
    expect(inputPriceRange(entries, [])).toBeNull()
  })

  it('is logarithmic, starts at the cheapest price and ends with no limit', () => {
    const range = { min: 0.1, max: 10 }
    expect(priceFromSlider(0, range)).toBe(0.1)
    expect(priceFromSlider(PRICE_SLIDER_STEPS / 2, range)).toBeCloseTo(1, 1)
    expect(priceFromSlider(PRICE_SLIDER_STEPS, range)).toBeNull()
  })

  it('maps a limit back to the nearest slider position, no limit to the far end', () => {
    const range = { min: 0.1, max: 10 }
    expect(sliderPositionFor(null, range)).toBe(PRICE_SLIDER_STEPS)
    expect(sliderPositionFor(1, range)).toBe(PRICE_SLIDER_STEPS / 2)
    expect(sliderPositionFor(0.01, range)).toBe(0)
    expect(sliderPositionFor(500, range)).toBe(PRICE_SLIDER_STEPS - 1)
  })

  it('never reads below the price it was dragged to', () => {
    const range = { min: 0.125, max: 7.7 }
    for (let position = 0; position < PRICE_SLIDER_STEPS; position += 1) {
      const limit = priceFromSlider(position, range)!
      expect(limit).toBeGreaterThanOrEqual(range.min * (range.max / range.min) ** (position / PRICE_SLIDER_STEPS) - 1e-9)
    }
  })
})

describe('countDuplicateEntries', () => {
  it('counts surplus entries per provider + model and ignores entries without a model', () => {
    const a = named('1', 'openrouter', 'm')
    expect(countDuplicateEntries([a, named('2', 'gemini', 'm'), named('3', 'openrouter', 'n')])).toBe(0)
    expect(countDuplicateEntries([a, named('2', 'openrouter', 'm'), named('3', 'openrouter', 'm')])).toBe(2)
    expect(countDuplicateEntries([{ provider_type: 'gemini', vision_model: null }, { provider_type: 'gemini', vision_model: null }])).toBe(0)
  })
})

describe('sanitizePickerFilters', () => {
  it('keeps valid stored filters and repairs anything else', () => {
    expect(sanitizePickerFilters({ query: 'flash', provider: 'gemini', maxInputPrice: 0.5 })).toEqual({
      query: 'flash', provider: 'gemini', maxInputPrice: 0.5,
    })
    expect(sanitizePickerFilters({ query: 3, provider: null, maxInputPrice: -1 })).toEqual({ query: '', provider: '', maxInputPrice: null })
    expect(sanitizePickerFilters(null)).toEqual({ query: '', provider: '', maxInputPrice: null })
  })
})

describe('isRedundantName', () => {
  it('treats a name that only restates the model as redundant', () => {
    expect(isRedundantName(named('a', 'gemini', 'gemini-2.5-flash'))).toBe(true)
    expect(isRedundantName(named('a', 'gemini', 'gemini-2.5-flash', 'Gemini 2.5 Flash'))).toBe(true)
    expect(isRedundantName(named('a', 'openrouter', 'google/gemini-2.5-flash', 'Gemini 2.5 Flash'))).toBe(true)
  })

  it('keeps a name that says something else', () => {
    expect(isRedundantName(named('a', 'openrouter', 'qwen/qwen-vl', 'Cheap bulk tagger'))).toBe(false)
    expect(isRedundantName(named('a', 'gemini', 'gemini-2.5-pro', 'Основная'))).toBe(false)
  })
})
