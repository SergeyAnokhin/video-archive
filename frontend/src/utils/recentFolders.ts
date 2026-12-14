const STORAGE_KEY = 'video-archive:recent-folders'
const MAX_ENTRIES = 10

// Recently used folders for the player's "move to a recent folder" button:
// folders a video was opened from *and* folders a video was moved into (so a
// freshly used destination shows up at once, even if it was never opened).
// Deduped, most recent first.
export function recordRecentFolder(path: string) {
  const next = [path, ...getRecentFolders().filter((existing) => existing !== path)].slice(0, MAX_ENTRIES)
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
}

export function getRecentFolders(): string[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? '[]')
    return Array.isArray(parsed) ? parsed.filter((path): path is string => typeof path === 'string') : []
  } catch {
    return []
  }
}

const MOVE_MENU_STORAGE_KEY = 'video-archive:move-menu-recent'
export const MOVE_MENU_RECENT_LIMIT = 3

// Per-folder history for DirectoryMoveMenu: for each parent folder, the
// subfolders most recently picked from its list (most recent first, deduped),
// so the menu can pin them above the alphabetical rest.
function readMoveMenuRecents(): Record<string, string[]> {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(MOVE_MENU_STORAGE_KEY) ?? '{}')
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

export function getMoveMenuRecents(parentPath: string): string[] {
  const list = readMoveMenuRecents()[parentPath]
  return Array.isArray(list) ? list.filter((path): path is string => typeof path === 'string') : []
}

export function recordMoveMenuPick(parentPath: string, childPath: string) {
  const all = readMoveMenuRecents()
  all[parentPath] = [childPath, ...getMoveMenuRecents(parentPath).filter((p) => p !== childPath)].slice(
    0,
    MOVE_MENU_RECENT_LIMIT,
  )
  window.localStorage.setItem(MOVE_MENU_STORAGE_KEY, JSON.stringify(all))
}

const NAV_STORAGE_KEY = 'video-archive:folder-nav-history'
const NAV_MAX_ENTRIES = 10

// A separate, deduped most-recent-first list of folders navigated to in the
// library view (sidebar tree, breadcrumb, folder cards) -- powers the
// quick-jump "recent folders" button. Kept apart from
// recordRecentFolder/getRecentFolders above, which feeds FolderQuickActions'
// recent-folders move menu.
export function recordFolderVisit(path: string) {
  const next = [path, ...getRecentFolderVisits().filter((existing) => existing !== path)].slice(0, NAV_MAX_ENTRIES)
  window.localStorage.setItem(NAV_STORAGE_KEY, JSON.stringify(next))
}

export function getRecentFolderVisits(): string[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(NAV_STORAGE_KEY) ?? '[]')
    return Array.isArray(parsed) ? parsed.filter((path): path is string => typeof path === 'string') : []
  } catch {
    return []
  }
}
