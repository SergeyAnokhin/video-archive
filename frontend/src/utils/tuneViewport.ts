// Shared zoom/pan geometry of the tuning comparison window. One viewport
// `{zoom, cx, cy}` drives every player tile: `(cx, cy)` is the point of the
// frame (0..1 of its width/height) shown in the centre of each tile, so
// variants with different pixel sizes still show the same region.

export interface TuneViewport {
  zoom: number
  cx: number
  cy: number
}

export type TuneFit = 'contain' | 'cover'

export interface Size {
  w: number
  h: number
}

export const MIN_ZOOM = 1
export const MAX_ZOOM = 16
export const DEFAULT_VIEWPORT: TuneViewport = { zoom: 1, cx: 0.5, cy: 0.5 }

/** Size of the frame inside `tile` at zoom 1. */
function baseSize(tile: Size, video: Size, fit: TuneFit): Size {
  const sx = tile.w / video.w
  const sy = tile.h / video.h
  const scale = fit === 'cover' ? Math.max(sx, sy) : Math.min(sx, sy)
  return { w: video.w * scale, h: video.h * scale }
}

function clampAxis(center: number, shown: number, tile: number): number {
  if (shown <= tile) return 0.5
  const half = tile / 2 / shown
  return Math.min(1 - half, Math.max(half, center))
}

/** Keeps the viewport inside the frame for *this* tile (an axis smaller than
 * the tile is centred). Applied at render time per tile, never written back
 * to the shared state, so tiles of different shape can't fight each other. */
export function clampViewport(vp: TuneViewport, tile: Size, video: Size, fit: TuneFit): TuneViewport {
  const zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, vp.zoom))
  if (tile.w <= 0 || tile.h <= 0 || video.w <= 0 || video.h <= 0) return { ...vp, zoom }
  const base = baseSize(tile, video, fit)
  return {
    zoom,
    cx: clampAxis(vp.cx, base.w * zoom, tile.w),
    cy: clampAxis(vp.cy, base.h * zoom, tile.h),
  }
}

/** Absolute placement of the frame inside the tile, in px. */
export function computeVideoRect(vp: TuneViewport, tile: Size, video: Size, fit: TuneFit) {
  const clamped = clampViewport(vp, tile, video, fit)
  const base = baseSize(tile, video, fit)
  const width = base.w * clamped.zoom
  const height = base.h * clamped.zoom
  return {
    width,
    height,
    left: tile.w / 2 - clamped.cx * width,
    top: tile.h / 2 - clamped.cy * height,
  }
}

/** New viewport after zooming to `zoom` while keeping the frame point under
 * `anchor` (tile px, from the tile's top-left) where it is. */
export function zoomAt(
  vp: TuneViewport, zoom: number, anchor: { x: number; y: number }, tile: Size, video: Size, fit: TuneFit,
): TuneViewport {
  const current = clampViewport(vp, tile, video, fit)
  const nextZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom))
  const base = baseSize(tile, video, fit)
  const u = current.cx + (anchor.x - tile.w / 2) / (base.w * current.zoom)
  const v = current.cy + (anchor.y - tile.h / 2) / (base.h * current.zoom)
  return clampViewport(
    {
      zoom: nextZoom,
      cx: u - (anchor.x - tile.w / 2) / (base.w * nextZoom),
      cy: v - (anchor.y - tile.h / 2) / (base.h * nextZoom),
    },
    tile, video, fit,
  )
}

/** New viewport after dragging the frame by `(dx, dy)` px in a tile. */
export function panBy(vp: TuneViewport, dx: number, dy: number, tile: Size, video: Size, fit: TuneFit): TuneViewport {
  const current = clampViewport(vp, tile, video, fit)
  const base = baseSize(tile, video, fit)
  return clampViewport(
    {
      zoom: current.zoom,
      cx: current.cx - dx / (base.w * current.zoom),
      cy: current.cy - dy / (base.h * current.zoom),
    },
    tile, video, fit,
  )
}
