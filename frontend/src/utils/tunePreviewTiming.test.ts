import { describe, expect, it } from 'vitest'
import { clipEncodeSeconds, clipWorkerName, formatClipTime } from './tunePreviewTiming'

const UNITS = { day: 'd', hour: 'h', minute: 'm', second: 's' }
const item = (over: Partial<{ started_at: string | null; finished_at: string | null; message: string | null }> = {}) => ({
  started_at: '2026-12-21T10:00:00+00:00',
  finished_at: '2026-12-21T10:00:04.250000+00:00',
  message: 'Clip produced.',
  ...over,
})

describe('clipEncodeSeconds', () => {
  it('is the difference between start and finish', () => {
    expect(clipEncodeSeconds(item())).toBeCloseTo(4.25)
  })

  it('is null until the clip has finished', () => {
    expect(clipEncodeSeconds(item({ finished_at: null }))).toBeNull()
    expect(clipEncodeSeconds(item({ started_at: null }))).toBeNull()
    expect(clipEncodeSeconds(undefined)).toBeNull()
  })
})

describe('clipWorkerName', () => {
  it('reads the worker from the completion message', () => {
    expect(clipWorkerName(item({ message: "Clip produced on worker 'Laptop'." }))).toBe('Laptop')
    expect(clipWorkerName(item({ message: "Clip produced on worker 'Bob's PC'." }))).toBe("Bob's PC")
  })

  it('is null for a clip encoded on this backend', () => {
    expect(clipWorkerName(item())).toBeNull()
    expect(clipWorkerName(item({ message: null }))).toBeNull()
  })
})

describe('formatClipTime', () => {
  it('keeps a decimal under a minute', () => {
    expect(formatClipTime(4.25, UNITS)).toBe('4.3s')
  })

  it('switches to minutes beyond that', () => {
    expect(formatClipTime(65, UNITS)).toBe('1m 5s')
  })
})
