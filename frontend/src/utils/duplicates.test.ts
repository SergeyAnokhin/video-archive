import { describe, expect, it } from 'vitest'
import {
  biggerResolution,
  biggerSize,
  orderPair,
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
