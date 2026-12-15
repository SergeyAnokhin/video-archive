import { useEffect, useRef } from 'react'

// Only one pop-up menu may be open at a time over the player / image viewer /
// info card (tag popover, your-tags popover, favorite-folder menus). Each menu
// announces itself when it opens, and every other open one closes; the menu
// also closes when the screen moves on to another file.
const EVENT = 'video-archive:menu-opened'

export function useExclusiveMenu(id: string, open: boolean, close: () => void, fileId: string) {
  const closeRef = useRef(close)
  const openRef = useRef(open)
  useEffect(() => {
    closeRef.current = close
    openRef.current = open
  })

  useEffect(() => {
    if (open) {
      window.dispatchEvent(new CustomEvent(EVENT, { detail: id }))
    }
  }, [id, open])

  useEffect(() => {
    function handleOpened(event: Event) {
      if ((event as CustomEvent<string>).detail !== id && openRef.current) {
        closeRef.current()
      }
    }
    window.addEventListener(EVENT, handleOpened)
    return () => window.removeEventListener(EVENT, handleOpened)
  }, [id])

  const lastFileId = useRef(fileId)
  useEffect(() => {
    if (lastFileId.current !== fileId) {
      lastFileId.current = fileId
      if (openRef.current) {
        closeRef.current()
      }
    }
  }, [fileId])
}
