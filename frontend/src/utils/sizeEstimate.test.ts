import { describe, expect, it } from 'vitest'
import { estimateFullSize, fragmentSeconds } from './sizeEstimate'

describe('sizeEstimate', () => {
  it('scales the clip size by the duration ratio', () => {
    expect(estimateFullSize(1_000_000, 10, 600)).toBe(60_000_000)
  })

  it('cannot estimate without a clip or a total duration', () => {
    expect(estimateFullSize(null, 10, 600)).toBeNull()
    expect(estimateFullSize(0, 10, 600)).toBeNull()
    expect(estimateFullSize(1000, 10, null)).toBeNull()
    expect(estimateFullSize(1000, 0, 600)).toBeNull()
  })

  it('cuts the fragment at the end of the source', () => {
    expect(fragmentSeconds(10, 10, 600)).toBe(10)
    expect(fragmentSeconds(595, 10, 600)).toBe(5)
    expect(fragmentSeconds(700, 10, 600)).toBe(0)
    expect(fragmentSeconds(10, 10, null)).toBe(10)
  })
})
