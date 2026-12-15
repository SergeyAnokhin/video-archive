import { useEffect, useRef } from 'react'

// Esc closes the topmost dialog. Dialogs register in a stack so that, with a
// dialog opened on top of another one (the info panel -> "Move" dialog), one
// press closes only the upper one. A field that handles Esc itself (the tag
// popovers) calls stopPropagation and the event never reaches this listener.
const stack: Array<() => void> = []

function handleKeyDown(event: KeyboardEvent) {
  if (event.code !== 'Escape' || event.defaultPrevented || stack.length === 0) {
    return
  }
  stack[stack.length - 1]()
}

/** True while some dialog registered through `useEscapeClose` is open. */
export function hasEscapeHandlers(): boolean {
  return stack.length > 0
}

export function useEscapeClose(onClose: () => void) {
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  })

  useEffect(() => {
    const handler = () => closeRef.current()
    if (stack.length === 0) {
      document.addEventListener('keydown', handleKeyDown)
    }
    stack.push(handler)
    return () => {
      stack.splice(stack.indexOf(handler), 1)
      if (stack.length === 0) {
        document.removeEventListener('keydown', handleKeyDown)
      }
    }
  }, [])
}
