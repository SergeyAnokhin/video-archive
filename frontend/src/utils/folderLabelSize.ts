// Font size of the folder name drawn over a folder card's preview
// (LibraryCards.tsx `FolderCard`). Exposed as the `--folder-label-size` CSS
// variable on the document root and remembered in localStorage (device-local
// display preference, like the collage aspect) so a reload doesn't flash the
// fallback size first.

const STORAGE_KEY = 'video-archive:folder-label-size'

export const FOLDER_LABEL_SIZE_MIN = 10
export const FOLDER_LABEL_SIZE_MAX = 36
export const FOLDER_LABEL_SIZE_DEFAULT = 16

function clamp(size: number): number {
  return Math.min(FOLDER_LABEL_SIZE_MAX, Math.max(FOLDER_LABEL_SIZE_MIN, Math.round(size)))
}

function applySize(size: number) {
  document.documentElement.style.setProperty('--folder-label-size', `${size}px`)
}

export function loadFolderLabelSize(): number {
  try {
    const stored = Number(window.localStorage.getItem(STORAGE_KEY))
    if (Number.isFinite(stored) && stored > 0) {
      return clamp(stored)
    }
  } catch {
    // Storage unavailable: fall back to the default.
  }
  return FOLDER_LABEL_SIZE_DEFAULT
}

export function saveFolderLabelSize(size: number): number {
  const next = clamp(size)
  applySize(next)
  try {
    window.localStorage.setItem(STORAGE_KEY, String(next))
  } catch {
    // Not remembered across reloads; still applied for this page.
  }
  return next
}

applySize(loadFolderLabelSize())
