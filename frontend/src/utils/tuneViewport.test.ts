import { describe, expect, it } from 'vitest'
import { clampViewport, computeVideoRect, DEFAULT_VIEWPORT, MAX_ZOOM, panBy, zoomAt } from './tuneViewport'

const tile = { w: 400, h: 300 }
const video = { w: 1600, h: 1200 }

describe('tuneViewport', () => {
  it('fits the whole frame at zoom 1 (contain)', () => {
    const rect = computeVideoRect(DEFAULT_VIEWPORT, tile, video, 'contain')
    expect(rect).toMatchObject({ width: 400, height: 300, left: 0, top: 0 })
  })

  it('letterboxes a wider frame and centres it', () => {
    const rect = computeVideoRect(DEFAULT_VIEWPORT, tile, { w: 1600, h: 600 }, 'contain')
    expect(rect.width).toBe(400)
    expect(rect.height).toBe(150)
    expect(rect.top).toBe(75)
  })

  it('shows the centre strip of a wide frame when covering a narrow tile', () => {
    const strip = { w: 100, h: 300 }
    const rect = computeVideoRect(DEFAULT_VIEWPORT, strip, { w: 1600, h: 900 }, 'cover')
    expect(rect.height).toBe(300)
    expect(rect.width).toBeCloseTo(533.33, 1)
    expect(rect.left).toBeCloseTo(-216.67, 1)
  })

  it('clamps zoom and keeps the viewport inside the frame', () => {
    const vp = clampViewport({ zoom: 99, cx: -3, cy: 4 }, tile, video, 'contain')
    expect(vp.zoom).toBe(MAX_ZOOM)
    expect(vp.cx).toBeCloseTo(0.5 / MAX_ZOOM)
    expect(vp.cy).toBeCloseTo(1 - 0.5 / MAX_ZOOM)
  })

  it('keeps the point under the cursor fixed while zooming', () => {
    const anchor = { x: 300, y: 75 }
    const before = computeVideoRect(DEFAULT_VIEWPORT, tile, video, 'contain')
    const u = (anchor.x - before.left) / before.width
    const v = (anchor.y - before.top) / before.height
    const vp = zoomAt(DEFAULT_VIEWPORT, 4, anchor, tile, video, 'contain')
    const after = computeVideoRect(vp, tile, video, 'contain')
    expect((anchor.x - after.left) / after.width).toBeCloseTo(u, 5)
    expect((anchor.y - after.top) / after.height).toBeCloseTo(v, 5)
  })

  it('shows the same frame region for a tile whose video has another resolution', () => {
    const vp = zoomAt(DEFAULT_VIEWPORT, 3, { x: 100, y: 100 }, tile, video, 'contain')
    const small = { w: 400, h: 300 }
    const a = computeVideoRect(vp, tile, video, 'contain')
    const b = computeVideoRect(vp, tile, small, 'contain')
    expect(b.left).toBeCloseTo(a.left, 5)
    expect(b.width).toBeCloseTo(a.width, 5)
  })

  it('pans by dragging and stops at the frame edge', () => {
    const zoomed = zoomAt(DEFAULT_VIEWPORT, 2, { x: 200, y: 150 }, tile, video, 'contain')
    const dragged = panBy(zoomed, -100, 0, tile, video, 'contain')
    expect(dragged.cx).toBeGreaterThan(zoomed.cx)
    const far = panBy(zoomed, -100000, 0, tile, video, 'contain')
    expect(far.cx).toBeCloseTo(0.75)
  })

  it('does not pan at zoom 1 in contain mode', () => {
    expect(panBy(DEFAULT_VIEWPORT, 50, 50, tile, video, 'contain')).toEqual(DEFAULT_VIEWPORT)
  })
})
