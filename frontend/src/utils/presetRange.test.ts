import { describe, expect, it } from 'vitest'
import { presetRange } from './presetRange'

const OPTIONS = ['ultrafast', 'fast', 'medium', 'slow', 'veryslow'] as const

describe('presetRange', () => {
  it('includes both ends and everything between them', () => {
    expect(presetRange(OPTIONS, 'medium', 'veryslow')).toEqual(['medium', 'slow', 'veryslow'])
  })

  it('keeps the A → B direction when A is the slower one', () => {
    expect(presetRange(OPTIONS, 'veryslow', 'fast')).toEqual(['veryslow', 'slow', 'medium', 'fast'])
  })

  it('is a single preset when both ends are the same', () => {
    expect(presetRange(OPTIONS, 'slow', 'slow')).toEqual(['slow'])
  })

  it('is empty for an unknown preset', () => {
    expect(presetRange(OPTIONS, 'medium', 'bogus' as never)).toEqual([])
  })
})
