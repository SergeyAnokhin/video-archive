import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fileIdsBetween, moveCursorIndex, type CursorMove, type NavItem } from '../utils/selection'

/**
 * Cursor + multi-select state of the library grid (Total Commander style):
 * the cursor walks every card, selection holds file ids only. Plain cursor
 * moves keep the selection; Shift+move or Shift+click selects the range from
 * the anchor; Space / Ctrl+click toggle one file.
 */
export function useLibrarySelection(items: NavItem[]) {
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set())
  const [cursorKey, setCursorKey] = useState<string | null>(null)
  const anchorKeyRef = useRef<string | null>(null)

  // The listing reloads (move, delete, refresh): forget what is gone.
  useEffect(() => {
    const present = new Set(items.filter((item) => item.kind === 'file').map((item) => item.id))
    setSelected((current) => {
      const kept = [...current].filter((id) => present.has(id))
      return kept.length === current.size ? current : new Set(kept)
    })
    setCursorKey((current) => (current && items.some((item) => item.key === current) ? current : null))
  }, [items])

  const selectedFileIds = useMemo(
    () => items.filter((item) => item.kind === 'file' && selected.has(item.id)).map((item) => item.id),
    [items, selected],
  )

  const toggleFile = useCallback((fileId: string) => {
    const key = `file:${fileId}`
    anchorKeyRef.current = key
    setCursorKey(key)
    setSelected((current) => {
      const next = new Set(current)
      if (!next.delete(fileId)) {
        next.add(fileId)
      }
      return next
    })
  }, [])

  const selectRangeTo = useCallback(
    (key: string) => {
      const anchor = anchorKeyRef.current ?? cursorKey ?? key
      anchorKeyRef.current = anchor
      setCursorKey(key)
      setSelected(new Set(fileIdsBetween(items, anchor, key)))
    },
    [items, cursorKey],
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
        setSelected(new Set(fileIdsBetween(items, anchor, key)))
      } else {
        anchorKeyRef.current = key
      }
      setCursorKey(key)
    },
    [items, cursorKey],
  )

  const toggleCursor = useCallback(() => {
    const item = items.find((candidate) => candidate.key === cursorKey)
    if (item?.kind === 'file') {
      toggleFile(item.id)
    }
  }, [items, cursorKey, toggleFile])

  const selectAll = useCallback(() => {
    setSelected(new Set(items.filter((item) => item.kind === 'file').map((item) => item.id)))
  }, [items])

  const clear = useCallback(() => setSelected(new Set()), [])

  const setCursor = useCallback((key: string) => {
    anchorKeyRef.current = key
    setCursorKey(key)
  }, [])

  return { selected, selectedFileIds, cursorKey, toggleFile, selectRangeTo, moveCursor, toggleCursor, selectAll, clear, setCursor }
}
