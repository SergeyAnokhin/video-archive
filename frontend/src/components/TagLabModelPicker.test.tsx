// @vitest-environment jsdom
//
// Tag Lab model picker: options are ordered by the user's personal stars
// (priority order inside a group); the star control toggles off on a repeat
// click.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { ModelStar, ProviderEntry } from '../types/api'
import { StarRating } from './ModelMeters'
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
