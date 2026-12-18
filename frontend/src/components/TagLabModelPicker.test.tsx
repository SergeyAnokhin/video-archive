// @vitest-environment jsdom
//
// Tag Lab model picker: options are ordered by the user's personal stars
// (priority order inside a group); the star control toggles off on a repeat
// click.
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { ModelPricing, ModelQuality, ModelStar, ModelStats, ProviderEntry } from '../types/api'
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

describe('TagLabModelPicker search and filters', () => {
  afterEach(() => {
    cleanup()
    window.localStorage.clear()
  })

  function open(entries: ProviderEntry[]) {
    render(
      <TagLabModelPicker entries={entries} prices={[]} ratings={[]} stars={[]} value="a" onChange={() => {}} disabled={false} />,
    )
    fireEvent.click(screen.getAllByRole('button')[0])
  }
  // Scoped to the list: the provider <select> has <option>s of its own.
  const options = () => within(screen.getByRole('listbox')).queryAllByRole('option').map((option) => option.textContent)

  it('narrows the list as you type and says so when nothing matches', () => {
    open([entry('a', 'flash-1'), entry('b', 'pro-2')])
    const search = screen.getByRole('searchbox')
    fireEvent.change(search, { target: { value: 'pro' } })
    expect(options()).toEqual(['gemini/pro-2'])
    fireEvent.change(search, { target: { value: 'zzz' } })
    expect(options()).toEqual([])
    expect(screen.getByText(/No model matches|Нет моделей/)).not.toBeNull()
  })

  const mixed: ProviderEntry[] = [entry('a', 'm-a'), { ...entry('b', 'm-b'), provider_type: 'mistral', display_name: 'mistral/m-b' }]

  it('filters by provider', () => {
    open(mixed)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'mistral' } })
    expect(options()).toEqual(['mistral/m-b'])
  })

  it('remembers the filters between openings and visits until they are reset', () => {
    open(mixed)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'mistral' } })
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'm-b' } })
    fireEvent.click(screen.getAllByRole('button')[0]) // close
    fireEvent.click(screen.getAllByRole('button')[0]) // open again
    expect(options()).toEqual(['mistral/m-b'])
    expect((screen.getByRole('searchbox') as HTMLInputElement).value).toBe('m-b')

    cleanup() // a later visit: a fresh mount reads the stored filters
    open(mixed)
    expect(options()).toEqual(['mistral/m-b'])

    fireEvent.click(screen.getByRole('button', { name: /Reset filters|Сбросить фильтры/ }))
    expect(options()).toHaveLength(2)
  })

  it('ignores a remembered provider that is no longer configured', () => {
    window.localStorage.setItem('video-archive.tagLabModelFilters', JSON.stringify({ query: '', provider: 'gone', maxInputPrice: null }))
    open(mixed)
    expect(options()).toHaveLength(2)
  })
})

describe('TagLabModelPicker price presets', () => {
  afterEach(() => {
    cleanup()
    window.localStorage.clear()
  })

  const prices = [
    { provider_type: 'gemini', model_name: 'cheap', input_per_million: 0.1, output_per_million: 0.4 },
    { provider_type: 'gemini', model_name: 'mid', input_per_million: 0.4, output_per_million: 2 },
    { provider_type: 'gemini', model_name: 'smart', input_per_million: 1.25, output_per_million: 10 },
  ] as ModelPricing[]
  const options = () =>
    within(screen.getByRole('listbox')).queryAllByRole('option').map((option) => option.querySelector('.tag-lab-model-picker__pair')?.textContent)

  it('caps the input price with one tap and lifts the cap on a second tap', () => {
    render(
      <TagLabModelPicker
        entries={[entry('a', 'cheap'), entry('b', 'mid'), entry('c', 'smart')]}
        prices={prices} ratings={[]} stars={[]} value="a" onChange={() => {}} disabled={false}
      />,
    )
    fireEvent.click(screen.getAllByRole('button')[0])
    fireEvent.click(screen.getByRole('button', { name: '≤ $0.15' }))
    expect(options()).toEqual(['gemini/cheap'])
    fireEvent.click(screen.getByRole('button', { name: '≤ $0.5' }))
    expect(options()).toEqual(['gemini/cheap', 'gemini/mid'])
    fireEvent.click(screen.getByRole('button', { name: '≤ $0.5' }))
    expect(options()).toHaveLength(3)
  })
})

describe('StarRating', () => {
  afterEach(cleanup)

  it('sets a rating on click and clears it when the current star is clicked again', () => {
    const onChange = vi.fn()
    const { rerender } = render(<StarRating value={undefined} onChange={onChange} />)
    fireEvent.click(screen.getAllByRole('radio')[3])
    expect(onChange).toHaveBeenLastCalledWith(3)

    rerender(<StarRating value={3} onChange={onChange} />)
    fireEvent.click(screen.getAllByRole('radio')[3])
    expect(onChange).toHaveBeenLastCalledWith(null)
  })

  it('marks a bad model with the sign left of the stars, and clears it on a second click', () => {
    const onChange = vi.fn()
    const { rerender } = render(<StarRating value={undefined} onChange={onChange} />)
    const radios = screen.getAllByRole('radio')
    expect(radios).toHaveLength(6) // the sign + five stars
    fireEvent.click(radios[0])
    expect(onChange).toHaveBeenLastCalledWith(-1)

    rerender(<StarRating value={-1} onChange={onChange} />)
    expect(screen.getAllByRole('radio')[0].getAttribute('aria-checked')).toBe('true')
    fireEvent.click(screen.getAllByRole('radio')[0])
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
