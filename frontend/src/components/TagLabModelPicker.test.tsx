// @vitest-environment jsdom
//
// Tag Lab model picker: options are ordered by the user's personal stars
// (priority order inside a group); the star control toggles off on a repeat
// click.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { ModelQuality, ModelStar, ModelStats, ProviderEntry } from '../types/api'
import { QualityBadge, StarRating } from './ModelMeters'
import { TagLabModelPicker } from './TagLabModelPicker'

function entry(id: string, model: string): ProviderEntry {
  return {
    id, provider_type: 'gemini', display_name: `gemini/${model}`, enabled: true, vision_model: model,
    text_model: null, batch_enabled: false, notes: null, sort_order: 0, has_api_key: true, key_suffix: null,
    created_at: '', updated_at: '',
  }
}

describe('TagLabModelPicker', () => {
  afterEach(cleanup)

  it('lists higher-rated models first, keeping priority order inside a group', () => {
    const stars: ModelStar[] = [{ provider_type: 'gemini', model_name: 'm-c', stars: 4 }]
    render(
      <TagLabModelPicker
        entries={[entry('a', 'm-a'), entry('b', 'm-b'), entry('c', 'm-c')]}
        prices={[]}
        ratings={[]}
        stars={stars}
        value="a"
        onChange={() => {}}
        disabled={false}
      />,
    )
    fireEvent.click(screen.getAllByRole('button')[0])
    const options = screen.getAllByRole('option').map((option) => option.textContent)
    expect(options).toEqual(['gemini/m-c', 'gemini/m-a', 'gemini/m-b'])
  })
})

describe('StarRating', () => {
  afterEach(cleanup)

  it('sets a rating on click and clears it when the current star is clicked again', () => {
    const onChange = vi.fn()
    const { rerender } = render(<StarRating value={undefined} onChange={onChange} />)
    fireEvent.click(screen.getAllByRole('radio')[2])
    expect(onChange).toHaveBeenLastCalledWith(3)

    rerender(<StarRating value={3} onChange={onChange} />)
    fireEvent.click(screen.getAllByRole('radio')[2])
    expect(onChange).toHaveBeenLastCalledWith(null)
  })
})

function quality(overrides: Partial<ModelQuality>): ModelQuality {
  return {
    score: null, level: 'none', confidence: 0, attempts: 0, precision: null, recall: null, tags_kept: 0,
    tags_removed: 0, tags_added: 0, bench_files: 0, ignored_runs: 0, legacy_skipped: 0, ...overrides,
  }
}

describe('QualityBadge', () => {
  afterEach(cleanup)

  it('shows an empty ring and a hint when the model has no data', () => {
    const { container } = render(<QualityBadge quality={quality({})} benchF1={null} />)
    expect(container.querySelector('.quality-badge__dot--none')).not.toBeNull()
    expect(container.querySelectorAll('.quality-badge__bar--on')).toHaveLength(0)
    expect(container.querySelector('.quality-badge')?.getAttribute('title')).toMatch(/\S/)
  })

  it('colours the dot by level, lights bars by confidence and explains the score in the tooltip', () => {
    const { container } = render(
      <QualityBadge
        quality={quality({ score: 77, level: 'good', confidence: 2, attempts: 5, precision: 88, recall: 68, tags_kept: 9, bench_files: 2 })}
        benchF1={0.71}
      />,
    )
    expect(container.querySelector('.quality-badge__dot--good')).not.toBeNull()
    expect(container.querySelectorAll('.quality-badge__bar--on')).toHaveLength(2)
    const title = container.querySelector('.quality-badge')?.getAttribute('title') ?? ''
    expect(title).toContain('77')
    expect(title).toContain('88')
    expect(title).toContain('71')
  })

  it('is the first cell of a picker row', () => {
    const stats = { provider_type: 'gemini', model_name: 'm-a', quality: quality({ score: 40, level: 'bad', confidence: 1, attempts: 1 }) } as ModelStats
    const { container } = render(
      <TagLabModelPicker
        entries={[entry('a', 'm-a')]} prices={[]} ratings={[stats]} stars={[]} value="a" onChange={() => {}} disabled={false}
      />,
    )
    expect(container.querySelector('.tag-lab-model-picker__row')?.firstElementChild?.querySelector('.quality-badge__dot--bad')).not.toBeNull()
  })
})
