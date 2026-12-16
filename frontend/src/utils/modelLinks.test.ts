import { describe, expect, it } from 'vitest'
import { modelPageUrl } from './modelLinks'

describe('modelPageUrl', () => {
  it('links OpenRouter ids to their model page, keeping variant suffixes', () => {
    expect(modelPageUrl('openrouter', 'google/gemini-2.5-flash')).toBe('https://openrouter.ai/google/gemini-2.5-flash')
    expect(modelPageUrl('openrouter', 'google/gemma-3-27b-it:free')).toBe('https://openrouter.ai/google/gemma-3-27b-it:free')
  })

  it('links Gemini ids to the per-model docs page, tolerating a models/ prefix', () => {
    expect(modelPageUrl('gemini', 'gemini-2.5-flash')).toBe('https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash')
    expect(modelPageUrl('gemini', 'models/gemini-2.5-flash')).toBe('https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash')
  })

  it('sends FAL app ids to fal.ai and gateway ids to OpenRouter', () => {
    expect(modelPageUrl('fal', 'fal-ai/moondream2/visual-query')).toBe('https://fal.ai/models/fal-ai/moondream2/visual-query')
    expect(modelPageUrl('fal', 'anthropic/claude-sonnet-5')).toBe('https://openrouter.ai/anthropic/claude-sonnet-5')
  })

  it('falls back to the Mistral models overview', () => {
    expect(modelPageUrl('mistral', 'mistral-medium-latest')).toBe('https://docs.mistral.ai/models')
  })

  it('returns null without a model', () => {
    expect(modelPageUrl('openrouter', null)).toBeNull()
    expect(modelPageUrl('gemini', '  ')).toBeNull()
  })
})
