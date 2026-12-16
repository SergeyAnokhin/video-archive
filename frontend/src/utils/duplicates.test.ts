import { describe, expect, it } from 'vitest'
import type { JobSummary } from '../types/api'
import {
  biggerResolution,
  biggerSize,
  decideOnOpen,
  orderPair,
  pairDiff,
  pairKey,
  recommendKeep,
  visiblePairs,
  withoutFiles,
  type DuplicatePair,
  type DuplicateSide,
} from './duplicates'

function side(id: string, extra: Partial<DuplicateSide> = {}): DuplicateSide {
  return {
    id,
    relative_path: `dir/${id}.jpg`,
    file_name: `${id}.jpg`,
    kind: 'image',
    is_video_supported: false,
    is_image_supported: true,
    size_bytes: 1000,
    width: 1000,
    height: 1000,
    duration_seconds: null,
    has_preview_asset: false,
    preview_generated_at: null,
    in_favorite: false,
    ...extra,
  }
}

function pair(a: Partial<DuplicateSide>, b: Partial<DuplicateSide>, similarity = 90): DuplicatePair {
  return { similarity, exact: false, a: side('a', a), b: side('b', b) }
}

describe('recommendKeep', () => {
  it('prefers the copy in a starred folder over a bigger one', () => {
    const p = pair({ in_favorite: false, width: 4000, height: 3000 }, { in_favorite: true })
    expect(recommendKeep(p)).toBe('b')
  })

  it('then prefers more pixels, even in a smaller file', () => {
    const p = pair({ width: 800, height: 600, size_bytes: 9000 }, { width: 1600, height: 1200, size_bytes: 100 })
    expect(recommendKeep(p)).toBe('b')
  })

  it('falls back to the bigger file when resolutions are equal or unknown', () => {
    expect(recommendKeep(pair({ size_bytes: 500 }, { size_bytes: 900 }))).toBe('b')
    expect(recommendKeep(pair({ width: null, height: null, size_bytes: 900 }, { size_bytes: 500 }))).toBe('a')
  })

  it('has no opinion when nothing differs', () => {
    expect(recommendKeep(pair({}, {}))).toBeNull()
  })

  it('has no opinion when both are starred and otherwise equal', () => {
    expect(recommendKeep(pair({ in_favorite: true }, { in_favorite: true }))).toBeNull()
  })
})

describe('highlighting', () => {
  it('names the bigger side only when they differ', () => {
    expect(biggerSize(pair({ size_bytes: 10 }, { size_bytes: 20 }))).toBe('b')
    expect(biggerSize(pair({ size_bytes: 10 }, { size_bytes: 10 }))).toBeNull()
    expect(biggerSize(pair({ size_bytes: null }, { size_bytes: 10 }))).toBeNull()
    expect(biggerResolution(pair({ width: 100, height: 100 }, { width: 50, height: 50 }))).toBe('a')
  })
})

describe('orderPair / visiblePairs', () => {
  it('puts the recommended copy on the left and keeps the rest as it is', () => {
    const swapped = orderPair(pair({ size_bytes: 1 }, { size_bytes: 2 }))
    expect([swapped.a.id, swapped.b.id]).toEqual(['b', 'a'])
    const same = orderPair(pair({}, {}))
    expect([same.a.id, same.b.id]).toEqual(['a', 'b'])
  })

  it('filters by the similarity threshold', () => {
    const pairs = [pair({}, {}, 95), pair({}, {}, 80), pair({}, {}, 70)]
    expect(visiblePairs(pairs, 85)).toHaveLength(1)
    expect(visiblePairs(pairs, 70)).toHaveLength(3)
  })
})

describe('withoutFiles / pairKey', () => {
  it('drops every pair that involves a trashed file', () => {
    const p1 = { ...pair({}, {}), a: side('x'), b: side('y') }
    const p2 = { ...pair({}, {}), a: side('x'), b: side('z') }
    const p3 = { ...pair({}, {}), a: side('y'), b: side('z') }
    expect(withoutFiles([p1, p2, p3], ['x'])).toEqual([p3])
  })

  it('keys a pair the same way in either order', () => {
    const p = pair({}, {})
    expect(pairKey(p)).toBe(pairKey({ a: p.b, b: p.a }))
  })
})

describe('decideOnOpen', () => {
  const run = {
    job_id: 'j0',
    scope_path: '',
    kinds: ['video', 'image'],
    compared_files: 5,
    skipped_without_signature: 0,
    finished_at: '2026-12-15T10:00:00Z',
  }
  function job(status: JobSummary['status'], createdAt: string, jobType = 'duplicates'): JobSummary {
    return {
      id: `${jobType}-${status}-${createdAt}`,
      job_type: jobType,
      scope_type: 'source',
      scope_ref: null,
      scope_label: null,
      status,
      parameters: {},
      started_at: null,
      finished_at: null,
      summary_message: null,
      total_items: null,
      failed_item_count: 0,
      interrupted: false,
      created_at: createdAt,
      updated_at: createdAt,
    }
  }

  it('starts a search when nothing was ever searched', () => {
    expect(decideOnOpen(null, [])).toEqual({ kind: 'start' })
    expect(decideOnOpen(null, [job('running', '2026-12-15T11:00:00Z', 'rescan')])).toEqual({ kind: 'start' })
  })

  it('shows the stored result when there is nothing newer to report', () => {
    expect(decideOnOpen(run, [])).toEqual({ kind: 'show' })
    expect(decideOnOpen(run, [job('completed', '2026-12-15T10:00:00Z')])).toEqual({ kind: 'show' })
  })

  it('follows a search that is queued, running or paused', () => {
    for (const status of ['queued', 'running', 'paused'] as const) {
      expect(decideOnOpen(run, [job(status, '2026-12-15T11:00:00Z')]).kind).toBe('attach')
      expect(decideOnOpen(null, [job(status, '2026-12-15T11:00:00Z')]).kind).toBe('attach')
    }
  })

  it('offers to continue the latest failed or cancelled search, even with no result yet', () => {
    expect(decideOnOpen(null, [job('failed', '2026-12-15T11:00:00Z')]).kind).toBe('interrupted')
    expect(decideOnOpen(run, [job('cancelled', '2026-12-15T11:00:00Z')]).kind).toBe('interrupted')
  })

  it('ignores a failed attempt that is older than the stored result and judges by the newest job', () => {
    expect(decideOnOpen(run, [job('failed', '2026-12-15T09:00:00Z')])).toEqual({ kind: 'show' })
    const jobs = [job('failed', '2026-12-15T11:00:00Z'), job('completed', '2026-12-15T12:00:00Z')]
    expect(decideOnOpen(run, jobs)).toEqual({ kind: 'show' })
  })
})

describe('visiblePairs order', () => {
  it('lists the biggest files first, then the most alike', () => {
    const small = pair({}, {}, 99)
    small.a = side('s1', { size_bytes: 1_000 })
    small.b = side('s2', { size_bytes: 2_000 })
    const big = pair({}, {}, 80)
    big.a = side('b1', { size_bytes: 5_000_000 })
    big.b = side('b2', { size_bytes: 4_000_000 })
    const bigAlike = pair({}, {}, 90)
    bigAlike.a = side('c1', { size_bytes: 5_000_000 })
    bigAlike.b = side('c2', { size_bytes: 1 })
    expect(visiblePairs([small, big, bigAlike], 70).map((p) => p.a.id)).toEqual(['c1', 'b1', 's2'])
  })
})

describe('pairDiff', () => {
  it('flags only what differs', () => {
    const a = side('x', { relative_path: 'one/x.jpg', file_name: 'x.jpg' })
    const b = side('y', { relative_path: 'two/x.jpg', file_name: 'x.jpg', size_bytes: 2_000_000 })
    expect(pairDiff({ a, b })).toEqual({
      name: false,
      folder: true,
      size: true,
      resolution: false,
      duration: false,
    })
  })

  it('treats the same length rounded to the second, and a missing one, as different from a known one', () => {
    const base = { kind: 'video' as const }
    expect(pairDiff({ a: side('a', { ...base, duration_seconds: 10.2 }), b: side('b', { ...base, duration_seconds: 9.9 }) }).duration).toBe(false)
    expect(pairDiff({ a: side('a', { ...base, duration_seconds: 10 }), b: side('b', { ...base, duration_seconds: null }) }).duration).toBe(true)
  })
})
