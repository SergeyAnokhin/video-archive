import { describe, expect, it } from 'vitest'
import { computeSyncCorrection } from './syncedPlayback'

describe('computeSyncCorrection', () => {
  it('leaves an in-sync video alone', () => {
    expect(computeSyncCorrection(2, 2.01, 0)).toEqual({ rate: 1 })
  })

  it('accounts for the per-video offset', () => {
    expect(computeSyncCorrection(2, 12, 10)).toEqual({ rate: 1 })
    expect(computeSyncCorrection(2, 2, 10)).toEqual({ seekTo: 12 })
  })

  it('seeks when far off', () => {
    expect(computeSyncCorrection(5, 4.5, 0)).toEqual({ seekTo: 5 })
    expect(computeSyncCorrection(5, 5.6, 0)).toEqual({ seekTo: 5 })
  })

  it('slows down a video running ahead and speeds up one behind', () => {
    const ahead = computeSyncCorrection(5, 5.1, 0)
    const behind = computeSyncCorrection(5, 4.9, 0)
    expect('rate' in ahead && ahead.rate).toBeLessThan(1)
    expect('rate' in behind && behind.rate).toBeGreaterThan(1)
  })

  it('never goes below zero when seeking', () => {
    expect(computeSyncCorrection(-1, 3, 0)).toEqual({ seekTo: 0 })
  })
})
