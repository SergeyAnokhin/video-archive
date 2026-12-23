import { useCallback, useEffect, useRef, useState } from 'react'
import { modalCount } from '../utils/hotkeys'
import type { ActiveSearch } from '../utils/searchQuery'
import { hasEscapeHandlers } from './useEscapeClose'

/** What the library shows. Each change is one step of the browser history. */
export interface AppLocation {
  path: string
  search: ActiveSearch | null
  /** The largest-files list instead of a folder. */
  largest: boolean
}

interface Entry extends AppLocation {
  /** Position within the app's own history entries. */
  index: number
}

// The folder is in the address bar (`?path=`), so a reload or a bookmark opens
// it again; the rest lives in the history entry's state.
function readEntry(): Entry {
  const state = window.history.state as Partial<Entry> | null
  return {
    path: new URLSearchParams(window.location.search).get('path') ?? '',
    search: state?.search ?? null,
    largest: state?.largest ?? false,
    index: state?.index ?? 0,
  }
}

function writeEntry(method: 'pushState' | 'replaceState', { path, search, largest, index }: Entry) {
  const params = new URLSearchParams(window.location.search)
  if (path) {
    params.set('path', path)
  } else {
    params.delete('path')
  }
  const query = params.toString().replaceAll('%2F', '/')
  window.history[method]({ search, largest, index }, '', `${window.location.pathname}${query ? `?${query}` : ''}`)
}

/** The library's location, walked by the browser's Back and Forward buttons.
 *  While a dialog or a menu is open, those buttons close it instead, like Esc,
 *  and the library stays where it is. */
export function useAppLocation(): [AppLocation, (patch: Partial<AppLocation>) => void] {
  const [entry, setEntry] = useState(readEntry)
  const currentRef = useRef(entry)

  const navigate = useCallback((patch: Partial<AppLocation>) => {
    const current = currentRef.current
    const next = { ...current, ...patch }
    const samePlace =
      next.path === current.path && next.largest === current.largest && next.search?.label === current.search?.label
    if (!samePlace) {
      next.index += 1
    }
    currentRef.current = next
    writeEntry(samePlace ? 'replaceState' : 'pushState', next)
    setEntry(next)
  }, [])

  useEffect(() => {
    writeEntry('replaceState', currentRef.current)
    let steppingBack = false

    function handlePopState() {
      if (steppingBack) {
        steppingBack = false
        return
      }
      const target = readEntry()
      if (modalCount() > 0 || hasEscapeHandlers()) {
        // A popstate cannot be cancelled, only walked back.
        const delta = currentRef.current.index - target.index
        if (delta !== 0) {
          steppingBack = true
          window.history.go(delta)
        }
        document.body.dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true, cancelable: true }),
        )
        return
      }
      currentRef.current = target
      setEntry(target)
    }

    window.addEventListener('popstate', handlePopState)
    return () => window.removeEventListener('popstate', handlePopState)
  }, [])

  return [entry, navigate]
}
