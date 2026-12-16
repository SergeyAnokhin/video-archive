import { describe, expect, it } from 'vitest'
import type { ModelPricing, ModelStar, ProviderEntry } from '../types/api'
import { blendedPrice, priceFill, sortByStars } from './modelMeters'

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
