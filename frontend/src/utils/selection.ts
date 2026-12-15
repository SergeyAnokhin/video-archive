// Pure logic behind the library's Total Commander-style keyboard navigation and
// multi-select. The grid shows folders first, then files; the cursor can sit on
// either, but only files are ever selected.

export interface NavItem {
  /** Unique across the grid: `dir:<path>` or `file:<id>`. */
  key: string
  kind: 'dir' | 'file'
  /** Folder path or file id. */
  id: string
}

export type CursorMove = 'left' | 'right' | 'up' | 'down' | 'home' | 'end'

/** Cursor index after a move, clamped to the grid; `current` -1 means no cursor yet. */
export function moveCursorIndex(count: number, current: number, move: CursorMove, columns: number): number {
  if (count === 0) {
    return -1
  }
  if (current < 0) {
    return move === 'end' ? count - 1 : 0
  }
  const cols = Math.max(1, columns)
  let next = current
  switch (move) {
    case 'left':
      next = current - 1
      break
    case 'right':
      next = current + 1
      break
    case 'up':
      next = current - cols
      break
    case 'down':
      // Moving down from a short last row lands on the very last item instead
      // of doing nothing.
      next = current + cols
      if (next >= count && Math.floor(current / cols) < Math.floor((count - 1) / cols)) {
        next = count - 1
      }
      break
    case 'home':
      next = 0
      break
    case 'end':
      next = count - 1
      break
  }
  return Math.min(count - 1, Math.max(0, next))
}

/** Ids of the files between two grid positions (inclusive); folders are skipped. */
export function fileIdsBetween(items: NavItem[], fromKey: string, toKey: string): string[] {
  const from = items.findIndex((item) => item.key === fromKey)
  const to = items.findIndex((item) => item.key === toKey)
  if (from < 0 || to < 0) {
    return []
  }
  const [start, end] = from <= to ? [from, to] : [to, from]
  return items.slice(start, end + 1).filter((item) => item.kind === 'file').map((item) => item.id)
}

/** The arrow/Home/End key as a cursor move, or null for any other key. */
export function cursorMoveForCode(code: string): CursorMove | null {
  switch (code) {
    case 'ArrowLeft':
      return 'left'
    case 'ArrowRight':
      return 'right'
    case 'ArrowUp':
      return 'up'
    case 'ArrowDown':
      return 'down'
    case 'Home':
      return 'home'
    case 'End':
      return 'end'
    default:
      return null
  }
}
