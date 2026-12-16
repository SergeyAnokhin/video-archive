import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronDown, ChevronUp, Folder, History } from 'lucide-react'
import { api, tryApi } from '../api/client'
import { useEscapeClose } from '../hooks/useEscapeClose'
import { useExclusiveMenu } from '../hooks/useExclusiveMenu'
import { useMenuKeys } from '../hooks/useMenuKeys'
import type { DirectoryEntry, FavoriteDirectory } from '../types/api'
import { isTypingTarget, modalCount } from '../utils/hotkeys'
import { keepInViewport } from '../utils/keepInViewport'
import { getRecentFolders, recordFolderVisit, recordRecentFolder } from '../utils/recentFolders'
import { DirectoryMoveMenu } from './DirectoryMoveMenu'
import { HistoryFolderMenu } from './HistoryFolderMenu'
import { getMoveConflict, MoveConflictDialog, type MoveConflict } from './MoveConflictDialog'
import './FolderQuickActions.css'

interface FolderQuickActionsProps {
  fileId: string
  onMoved: () => void
  // Which way the menus open: 'down' for a row at the top of the screen,
  // 'up' for one in the bottom corner (the video player).
  placement?: 'down' | 'up'
  // Keyboard control (the player and image viewer): 1-9 open the Nth favorite
  // (moving at once when it has no subfolders), 0 the recent-folders list;
  // inside a menu arrows / type-ahead / Enter pick the destination.
  keyboard?: boolean
}

// Mounted only while a menu is open so Esc closes the menu before it can close
// the screen the row sits on.
function MenuEscape({ onClose }: { onClose: () => void }) {
  useEscapeClose(onClose)
  return null
}

// Shared button row used by PlaybackModal, ImageViewerModal and
// FileInfoPanel: a "recent folders" button (leftmost) plus one button per
// favorite folder, all moving the current file there. A favorite that has
// subfolders is marked with a chevron and opens a pick-a-subfolder menu
// instead of moving at once.
export function FolderQuickActions({ fileId, onMoved, placement = 'down', keyboard = false }: FolderQuickActionsProps) {
  const { t } = useTranslation()
  const [favorites, setFavorites] = useState<FavoriteDirectory[]>([])
  const [openMenu, setOpenMenu] = useState<string | null>(null) // a favorite's path, 'history', or null
  const [checkingPath, setCheckingPath] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [parentPaths, setParentPaths] = useState<Set<string>>(new Set()) // favorites that have subfolders
  const [conflict, setConflict] = useState<{ path: string; conflict: MoveConflict } | null>(null)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const history = getRecentFolders()
  useExclusiveMenu('folders', openMenu !== null, () => setOpenMenu(null), fileId)

  useEffect(() => {
    let cancelled = false
    tryApi<{ favorites: FavoriteDirectory[] }>('/api/directories/favorites')
      .then(async (json) => {
        const loaded = json?.favorites ?? []
        if (cancelled) {
          return
        }
        setFavorites(loaded)
        const withChildren = await Promise.all(
          loaded.map(async (fav) => {
            const children = await tryApi<{ directories: DirectoryEntry[] }>(
              `/api/directories/children?path=${encodeURIComponent(fav.path)}`,
            )
            return (children?.directories ?? []).length > 0 ? fav.path : null
          }),
        )
        if (!cancelled) {
          setParentPaths(new Set(withChildren.filter((path): path is string => path !== null)))
        }
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!openMenu) {
      return
    }
    function handleClickOutside(event: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpenMenu(null)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [openMenu])

  async function moveTo(path: string) {
    setError(null)
    try {
      await api(`/api/files/${fileId}/move`, {
        method: 'POST',
        body: { target_directory: path },
      })
      recordFolderVisit(path)
      recordRecentFolder(path)
      setOpenMenu(null)
      onMoved()
    } catch (err) {
      const moveConflict = getMoveConflict(err)
      if (moveConflict) {
        setConflict({ path, conflict: moveConflict })
        return
      }
      setError(err instanceof Error ? err.message : String(err))
    }
  }

  async function handleFavoriteClick(fav: FavoriteDirectory) {
    if (openMenu === fav.path) {
      setOpenMenu(null)
      return
    }
    setCheckingPath(fav.path)
    setError(null)
    try {
      const json = await tryApi<{ directories: DirectoryEntry[] }>(
        `/api/directories/children?path=${encodeURIComponent(fav.path)}`,
      )
      if ((json?.directories ?? []).length === 0) {
        await moveTo(fav.path)
      } else {
        setOpenMenu(fav.path)
      }
    } finally {
      setCheckingPath(null)
    }
  }

  const historyIndex = useMenuKeys(keyboard && openMenu === 'history', {
    count: history.length,
    labelOf: (index) => history[index]?.split('/').pop() || null,
    onEnter: (index) => void moveTo(history[index]),
    resetKey: 'history',
  })

  // Digits are matched by physical key (Digit1..9 / Numpad), so French AZERTY
  // works without Shift. Re-registered every render so `favorites` and the
  // handlers are never stale; on `window` so it runs ahead of the player.
  useEffect(() => {
    if (!keyboard) {
      return
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (
        event.ctrlKey ||
        event.altKey ||
        event.metaKey ||
        event.repeat ||
        isTypingTarget(event.target) ||
        modalCount() > 1
      ) {
        return
      }
      const match = /^(?:Digit|Numpad)(\d)$/.exec(event.code)
      if (!match) {
        return
      }
      const digit = Number(match[1])
      if (digit === 0) {
        if (history.length === 0) {
          return
        }
        setOpenMenu(openMenu === 'history' ? null : 'history')
      } else if (favorites[digit - 1]) {
        void handleFavoriteClick(favorites[digit - 1])
      } else {
        return
      }
      event.preventDefault()
      event.stopPropagation()
    }
    window.addEventListener('keydown', handleKeyDown, true)
    return () => window.removeEventListener('keydown', handleKeyDown, true)
  })

  if (favorites.length === 0 && history.length === 0) {
    return null
  }

  const MenuChevron = placement === 'up' ? ChevronUp : ChevronDown

  return (
    <div className={`folder-quick-actions${placement === 'up' ? ' folder-quick-actions--up' : ''}`} ref={containerRef}>
      {history.length > 0 && (
        <div className="folder-quick-actions__item">
          <button
            type="button"
            className="folder-quick-actions__button"
            aria-label={t('library.folderHistory')}
            title={keyboard ? `${t('library.folderHistory')} (0)` : t('library.folderHistory')}
            onClick={() => setOpenMenu(openMenu === 'history' ? null : 'history')}
          >
            <History size={14} />
          </button>
          {openMenu === 'history' && (
            <div className="folder-quick-actions__history-menu" ref={keepInViewport} onClick={(event) => event.stopPropagation()}>
              <HistoryFolderMenu
                paths={history}
                rootLabel={t('library.root')}
                onSelect={(path) => void moveTo(path)}
                activeIndex={keyboard ? historyIndex : undefined}
              />
            </div>
          )}
        </div>
      )}

      {openMenu && <MenuEscape onClose={() => setOpenMenu(null)} />}

      {favorites.map((fav, favIndex) => (
        <div className="folder-quick-actions__item" key={fav.path}>
          <button
            type="button"
            className="folder-quick-actions__button"
            title={keyboard && favIndex < 9 ? `${fav.path || t('library.root')} (${favIndex + 1})` : fav.path || t('library.root')}
            onClick={() => void handleFavoriteClick(fav)}
            disabled={checkingPath === fav.path}
          >
            {keyboard && favIndex < 9 && <span className="folder-quick-actions__key">{favIndex + 1}</span>}
            <Folder size={14} /> {fav.name}
            {parentPaths.has(fav.path) && <MenuChevron size={12} className="folder-quick-actions__chevron" />}
          </button>
          {openMenu === fav.path && (
            <DirectoryMoveMenu
              rootPath={fav.path}
              rootName={fav.name}
              onPick={(path) => void moveTo(path)}
              keyboard={keyboard}
            />
          )}
        </div>
      ))}

      {error && <div className="folder-quick-actions__error">{error}</div>}

      {conflict && (
        <MoveConflictDialog
          fileId={fileId}
          targetDirectory={conflict.path}
          conflict={conflict.conflict}
          onResolved={() => {
            recordFolderVisit(conflict.path)
            recordRecentFolder(conflict.path)
            setOpenMenu(null)
            onMoved()
          }}
          onCancel={() => setConflict(null)}
        />
      )}
    </div>
  )
}
