import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, Check, ChevronRight, Folder, FolderPlus } from 'lucide-react'
import { tryApi } from '../api/client'
import { useMenuKeys } from '../hooks/useMenuKeys'
import type { DirectoryEntry } from '../types/api'
import { keepInViewport } from '../utils/keepInViewport'
import { getMoveMenuRecents, recordMoveMenuPick } from '../utils/recentFolders'
import { CreateFolderDialog } from './CreateFolderDialog'
import './DirectoryMoveMenu.css'

interface DirectoryMoveMenuProps {
  rootPath: string
  rootName: string
  onPick: (path: string) => void
  /** Keyboard control (arrows, Enter, type-ahead) -- the player's folder row. */
  keyboard?: boolean
}

// Compact anchored flyout for picking a move destination under a favorite
// folder: "move here" for the level currently shown, plus lazily-loaded
// subfolders -- clicking a subfolder moves the file straight into it, its own
// chevron drills one level deeper instead (back button to go up). Deliberately
// separate from MoveFileDialog's always-expanded tree -- that dialog starts
// browsing from the source root, this one starts (and stays) rooted at a
// single folder and shows one level at a time in a small popover.
export function DirectoryMoveMenu({ rootPath, rootName, onPick, keyboard = false }: DirectoryMoveMenuProps) {
  const { t } = useTranslation()
  const [stack, setStack] = useState<{ path: string; name: string }[]>([{ path: rootPath, name: rootName }])
  const [children, setChildren] = useState<DirectoryEntry[] | null>(null)
  const [loading, setLoading] = useState(false)
  const [creatingFolder, setCreatingFolder] = useState(false)

  const current = stack[stack.length - 1]

  async function loadChildren(path: string) {
    setChildren(null)
    setLoading(true)
    try {
      const json = await tryApi<{ directories: DirectoryEntry[] }>(
        `/api/directories/children?path=${encodeURIComponent(path)}`,
      )
      setChildren(json?.directories ?? [])
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    let cancelled = false
    setChildren(null)
    setLoading(true)
    tryApi<{ directories: DirectoryEntry[] }>(`/api/directories/children?path=${encodeURIComponent(current.path)}`)
      .then((json) => {
        if (!cancelled) {
          setChildren(json?.directories ?? [])
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [current.path])

  // Subfolders last picked from this level go first (the last few, most recent
  // first), the rest stay alphabetical (the backend's order) below a divider.
  const { recent, rest } = useMemo(() => {
    const list = children ?? []
    const byPath = new Map(list.map((dir) => [dir.path, dir]))
    const recentDirs = getMoveMenuRecents(current.path)
      .map((path) => byPath.get(path))
      .filter((dir): dir is DirectoryEntry => dir !== undefined)
    const recentPaths = new Set(recentDirs.map((dir) => dir.path))
    return { recent: recentDirs, rest: list.filter((dir) => !recentPaths.has(dir.path)) }
  }, [children, current.path])

  // Row 0 is "move here", the rest are the subfolders in the order shown.
  const ordered = useMemo(() => [...recent, ...rest], [recent, rest])
  const activeIndex = useMenuKeys(keyboard && !creatingFolder, {
    count: ordered.length + 1,
    labelOf: (index) => (index === 0 ? null : ordered[index - 1].name),
    onEnter: (index) => (index === 0 ? pickHere() : pickChild(ordered[index - 1])),
    onRight: (index) => {
      const dir = index === 0 ? undefined : ordered[index - 1]
      if (dir?.has_subdirectories) {
        setStack((s) => [...s, { path: dir.path, name: dir.name }])
      }
    },
    onLeft: () => setStack((s) => (s.length > 1 ? s.slice(0, -1) : s)),
    resetKey: current.path,
  })
  const activeRef = useRef<HTMLElement | null>(null)
  useEffect(() => {
    activeRef.current?.scrollIntoView?.({ block: 'nearest' })
  }, [activeIndex, children])

  function pickChild(dir: DirectoryEntry) {
    recordMoveMenuPick(current.path, dir.path)
    onPick(dir.path)
  }

  function pickHere() {
    if (stack.length > 1) {
      recordMoveMenuPick(stack[stack.length - 2].path, current.path)
    }
    onPick(current.path)
  }

  function renderRow(dir: DirectoryEntry) {
    const isActive = keyboard && ordered[activeIndex - 1] === dir
    return (
      <div key={dir.path} className="directory-move-menu__child-row">
        <button
          type="button"
          ref={isActive ? (node) => void (activeRef.current = node) : undefined}
          className={`directory-move-menu__child${isActive ? ' directory-move-menu__child--active' : ''}`}
          onClick={() => pickChild(dir)}
        >
          <Folder size={14} />
          <span>{dir.name}</span>
        </button>
        {dir.has_subdirectories && (
          <button
            type="button"
            className="directory-move-menu__drill"
            aria-label={t('library.moveMenuOpenSubfolders', { name: dir.name })}
            title={t('library.moveMenuOpenSubfolders', { name: dir.name })}
            onClick={() => setStack((s) => [...s, { path: dir.path, name: dir.name }])}
          >
            <ChevronRight size={14} />
          </button>
        )}
      </div>
    )
  }

  return (
    <div className="directory-move-menu" ref={keepInViewport} onClick={(event) => event.stopPropagation()}>
      <div className="directory-move-menu__header">
        {stack.length > 1 && (
          <button
            type="button"
            className="directory-move-menu__back"
            aria-label={t('library.moveMenuBack')}
            onClick={() => setStack((s) => s.slice(0, -1))}
          >
            <ArrowLeft size={14} />
          </button>
        )}
        <span className="directory-move-menu__title" title={current.name}>
          {current.name}
        </span>
        <button
          type="button"
          className="directory-move-menu__new-folder"
          aria-label={t('library.moveMenuNewFolder')}
          title={t('library.moveMenuNewFolder')}
          onClick={() => setCreatingFolder(true)}
        >
          <FolderPlus size={14} />
        </button>
      </div>

      <button
        type="button"
        ref={keyboard && activeIndex === 0 ? (node) => void (activeRef.current = node) : undefined}
        className={`directory-move-menu__here${keyboard && activeIndex === 0 ? ' directory-move-menu__here--active' : ''}`}
        onClick={pickHere}
      >
        <Check size={14} /> {t('library.moveMenuHere')}
      </button>

      {loading && <p className="directory-move-menu__loading">{t('library.loading')}</p>}

      {children && children.length > 0 && (
        <div className="directory-move-menu__children">
          {recent.map(renderRow)}
          {recent.length > 0 && rest.length > 0 && <div className="directory-move-menu__divider" role="separator" />}
          {rest.map(renderRow)}
        </div>
      )}

      {creatingFolder && (
        <CreateFolderDialog
          parentPath={current.path}
          onClose={() => setCreatingFolder(false)}
          onCreated={() => {
            setCreatingFolder(false)
            void loadChildren(current.path)
          }}
        />
      )}
    </div>
  )
}
