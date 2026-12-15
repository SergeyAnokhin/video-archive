import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { itemsBetween, moveCursorIndex, type CursorMove, type NavItem } from '../utils/selection'

/**
 * Cursor + multi-select state of the library grid (Total Commander style):
 * the cursor walks every card; the selection holds file ids and folder paths.
 * Plain cursor moves keep the selection; Shift+move or Shift+click selects the
 * range from the anchor; Space / Ctrl+click toggle one card.
 */
export function useLibrarySelection(items: NavItem[]) {
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [selectedDirs, setSelectedDirs] = useState<ReadonlySet<string>>(new Set())
  const [cursorKey, setCursorKey] = useState<string | null>(null)
  const anchorKeyRef = useRef<string | null>(null)

  // The listing reloads (move, delete, refresh, another folder): forget what is gone.
  useEffect(() => {
    const files = new Set(items.filter((item) => item.kind === 'file').map((item) => item.id))
    const dirs = new Set(items.filter((item) => item.kind === 'dir').map((item) => item.id))
    const prune = (current: ReadonlySet<string>, present: Set<string>) => {
      const kept = [...current].filter((id) => present.has(id))
      return kept.length === current.size ? current : new Set(kept)
    }
    setSelected((current) => prune(current, files))
    setSelectedDirs((current) => prune(current, dirs))
    setCursorKey((current) => (current && items.some((item) => item.key === current) ? current : null))
  }, [items])

  const selectedFileIds = useMemo(
    () => items.filter((item) => item.kind === 'file' && selected.has(item.id)).map((item) => item.id),
    [items, selected],
  )
  const selectedDirPaths = useMemo(
    () => items.filter((item) => item.kind === 'dir' && selectedDirs.has(item.id)).map((item) => item.id),
    [items, selectedDirs],
  )

  const applyRange = useCallback(
    (from: string, to: string) => {
      const range = itemsBetween(items, from, to)
      setSelected(new Set(range.filter((item) => item.kind === 'file').map((item) => item.id)))
      setSelectedDirs(new Set(range.filter((item) => item.kind === 'dir').map((item) => item.id)))
    },
    [items],
  )

  const toggleIn = useCallback((setter: typeof setSelected, id: string) => {
    setter((current) => {
      const next = new Set(current)
      if (!next.delete(id)) {
        next.add(id)
      }
      return next
    })
  }, [])

  const toggleFile = useCallback(
    (fileId: string) => {
      const key = `file:${fileId}`
      anchorKeyRef.current = key
      setCursorKey(key)
      toggleIn(setSelected, fileId)
    },
    [toggleIn],
  )

  const toggleDir = useCallback(
    (path: string) => {
      const key = `dir:${path}`
      anchorKeyRef.current = key
      setCursorKey(key)
      toggleIn(setSelectedDirs, path)
    },
    [toggleIn],
  )

  const selectRangeTo = useCallback(
    (key: string) => {
      const anchor = anchorKeyRef.current ?? cursorKey ?? key
      anchorKeyRef.current = anchor
      setCursorKey(key)
      applyRange(anchor, key)
    },
    [applyRange, cursorKey],
  )

  const moveCursor = useCallback(
    (move: CursorMove, columns: number, extend: boolean) => {
      const current = cursorKey ? items.findIndex((item) => item.key === cursorKey) : -1
      const index = moveCursorIndex(items.length, current, move, columns)
      if (index < 0) {
        return
      }
      const key = items[index].key
      if (extend) {
        const anchor = anchorKeyRef.current ?? cursorKey ?? key
        anchorKeyRef.current = anchor
        applyRange(anchor, key)
      } else {
        anchorKeyRef.current = key
      }
      setCursorKey(key)
    },
    [items, cursorKey, applyRange],
  )

  const toggleCursor = useCallback(() => {
    const item = items.find((candidate) => candidate.key === cursorKey)
    if (item?.kind === 'file') {
      toggleFile(item.id)
    } else if (item?.kind === 'dir') {
      toggleDir(item.id)
    }
  }, [items, cursorKey, toggleFile, toggleDir])

  const selectAll = useCallback(() => {
    setSelected(new Set(items.filter((item) => item.kind === 'file').map((item) => item.id)))
    setSelectedDirs(new Set(items.filter((item) => item.kind === 'dir').map((item) => item.id)))
  }, [items])

  const clear = useCallback(() => {
    setSelected(new Set())
    setSelectedDirs(new Set())
  }, [])

  const setCursor = useCallback((key: string) => {
    anchorKeyRef.current = key
    setCursorKey(key)
  }, [])

  return {
    selected,
    selectedDirs,
    selectedFileIds,
    selectedDirPaths,
    cursorKey,
    toggleFile,
    toggleDir,
    selectRangeTo,
    moveCursor,
    toggleCursor,
    selectAll,
    clear,
    setCursor,
  }
}
