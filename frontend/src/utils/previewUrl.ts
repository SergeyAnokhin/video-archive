// Preview assets are regenerated in place under a fixed URL, so the
// generation timestamp is appended as a version: the backend lets the
// browser cache a versioned URL indefinitely, and once a reloaded listing
// reports a new timestamp, <img> fetches the new asset instead.
//
// A manual refresh (the folder toolbar's refresh button, the info panel's
// file refresh) additionally stamps a per-browser refresh token onto the
// affected URLs, for an asset that changed on disk without a new timestamp.
// It lives in localStorage because the browser cache it works around is
// per-browser too, and must survive a page reload.

const STORAGE_KEY = 'video-archive:preview-refresh-tokens'
const MAX_ENTRIES = 2000

let tokens: Record<string, string> | null = null

function loadTokens(): Record<string, string> {
  if (tokens === null) {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? '{}')
      tokens = parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
    } catch {
      tokens = {}
    }
  }
  return tokens!
}

function fileKey(fileId: string): string {
  return `f:${fileId}`
}

function folderKey(path: string): string {
  return `d:${path}`
}

// Forces the browser to re-fetch the previews of these files and folders on
// their next render.
export function refreshPreviewCache(target: { fileIds?: string[]; folderPaths?: string[] }) {
  const current = loadTokens()
  const token = Date.now().toString(36)
  const keys = [...(target.fileIds ?? []).map(fileKey), ...(target.folderPaths ?? []).map(folderKey)]
  for (const key of keys) {
    // Re-insert so the key moves to the end: the oldest entries are dropped first.
    delete current[key]
    current[key] = token
  }
  const entries = Object.entries(current)
  tokens = Object.fromEntries(entries.slice(Math.max(0, entries.length - MAX_ENTRIES)))
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(tokens))
  } catch {
    // Storage unavailable: the refresh still applies for this page session.
  }
}

function withVersion(url: string, generatedAt: string | null | undefined, refreshKey: string): string {
  const params = new URLSearchParams()
  if (generatedAt) {
    params.set('v', generatedAt)
  }
  const token = loadTokens()[refreshKey]
  if (token) {
    params.set('r', token)
  }
  const query = params.toString()
  if (!query) {
    return url
  }
  return `${url}${url.includes('?') ? '&' : '?'}${query}`
}

export function fileCollageUrl(file: { id: string; preview_generated_at?: string | null }): string {
  return withVersion(`/api/files/${file.id}/preview.jpg`, file.preview_generated_at, fileKey(file.id))
}

// Small cached JPEG of a standalone image for grid tiles. Versioned by the
// image's own modified time + size (images have no `preview_generated_at`).
export function fileThumbUrl(file: { id: string; modified_at?: string | null; size_bytes?: number }): string {
  return withVersion(
    `/api/files/${file.id}/thumb.jpg`,
    `${file.modified_at ?? ''}|${file.size_bytes ?? ''}`,
    fileKey(file.id),
  )
}

// Animated previews: `[mp4, gif]`. New ones are MP4; one made by an older
// version is still a GIF, which `AnimatedPreview` tries second.
export function fileAnimatedUrls(file: { id: string; preview_generated_at?: string | null }): [string, string] {
  const url = (extension: string) =>
    withVersion(`/api/files/${file.id}/preview.${extension}`, file.preview_generated_at, fileKey(file.id))
  return [url('mp4'), url('gif')]
}

export function folderAnimatedUrls(dir: { path: string; folder_preview_generated_at?: string | null }): [string, string] {
  const url = (extension: string) =>
    withVersion(
      `/api/directories/preview.${extension}?path=${encodeURIComponent(dir.path)}`,
      dir.folder_preview_generated_at,
      folderKey(dir.path),
    )
  return [url('mp4'), url('gif')]
}
