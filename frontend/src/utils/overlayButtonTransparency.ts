// How see-through the round/square buttons drawn over a picture or video are
// (player, image viewer, info-card full-size view: nav, close, delete, tag,
// folder and seek buttons). Stored as a transparency percentage -- 0 = solid
// black, 100 = no background, only the icon -- and exposed as the
// `--overlay-btn-alpha` CSS variable (the background alpha, `1 - transparency`)
// on the document root. The default 45 reproduces the original `rgba(0,0,0,.55)`.
// Device-local like the folder label size, so a reload doesn't flash the default.

const STORAGE_KEY = 'video-archive:overlay-button-transparency'

export const OVERLAY_TRANSPARENCY_MIN = 0
export const OVERLAY_TRANSPARENCY_MAX = 100
export const OVERLAY_TRANSPARENCY_DEFAULT = 45

function clamp(value: number): number {
  return Math.min(OVERLAY_TRANSPARENCY_MAX, Math.max(OVERLAY_TRANSPARENCY_MIN, Math.round(value)))
}

function apply(transparency: number) {
  document.documentElement.style.setProperty('--overlay-btn-alpha', String((100 - transparency) / 100))
}

export function loadOverlayTransparency(): number {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (raw !== null && Number.isFinite(Number(raw))) {
      return clamp(Number(raw))
    }
  } catch {
    // Storage unavailable: fall back to the default.
  }
  return OVERLAY_TRANSPARENCY_DEFAULT
}

export function saveOverlayTransparency(value: number): number {
  const next = clamp(value)
  apply(next)
  try {
    window.localStorage.setItem(STORAGE_KEY, String(next))
  } catch {
    // Not remembered across reloads; still applied for this page.
  }
  return next
}

apply(loadOverlayTransparency())
