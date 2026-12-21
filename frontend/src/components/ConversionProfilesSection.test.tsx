// @vitest-environment jsdom
//
// Conversion profiles list: picking another profile's pencil (or a duplicate)
// must reload the edit form with that profile's values, not keep the first one.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { ConversionProfile } from '../types/api'
import { ConversionProfilesSection } from './ConversionProfilesSection'

function profile(id: string, name: string, maxDimension: number | null): ConversionProfile {
  return {
    id, name, is_default: false, video_codec: 'h265', container: 'mp4', max_dimension: maxDimension, crf: 26,
    drop_audio: true, hardware_accel: 'off', preset: 'medium', extra_encoder_args: null,
    created_at: '', updated_at: '',
  } as ConversionProfile
}

const PROFILES = [profile('a', 'Profile A', 720), profile('b', 'Profile B', null)]

vi.mock('../context/ConversionProfilesContext', () => ({
  useConversionProfiles: () => ({ profiles: PROFILES, refresh: vi.fn(async () => undefined) }),
}))
vi.mock('../hooks/useBackendStatus', () => ({ useBackendStatus: () => ({ phase: 'loading' }) }))

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline') }))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function nameInput(): HTMLInputElement {
  return screen.getAllByRole('textbox').find((el) => (el as HTMLInputElement).value.startsWith('Profile')) as HTMLInputElement
}

function maxDimensionInput(): HTMLInputElement {
  return document.querySelector('input[type=number][min="1"]') as HTMLInputElement
}

describe('ConversionProfilesSection', () => {
  it('reloads the form when another profile is picked for editing', () => {
    render(<ConversionProfilesSection />)
    const pencils = () => screen.getAllByRole('button').filter((button) => button.querySelector('svg.lucide-pencil'))

    fireEvent.click(pencils()[0])
    expect(nameInput().value).toBe('Profile A')
    expect(maxDimensionInput().value).toBe('720')

    fireEvent.click(pencils()[1])
    expect(nameInput().value).toBe('Profile B')
    // Profile B has no resolution limit: the field is empty again.
    expect(maxDimensionInput().value).toBe('')
  })
})
