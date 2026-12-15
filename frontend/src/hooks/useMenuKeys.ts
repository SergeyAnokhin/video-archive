import { useEffect, useRef, useState } from 'react'
import { isTypingTarget, modalCount } from '../utils/hotkeys'

interface MenuKeysOptions {
  /** Rows in the menu (row 0 is allowed to be a non-named "here" row). */
  count: number
  /** Name used by type-ahead for row `index`; null = not reachable by letters. */
  labelOf: (index: number) => string | null
  onEnter: (index: number) => void
  /** → on a row (drill into a subfolder). */
  onRight?: (index: number) => void
  /** ← / Backspace (go up one level). */
  onLeft?: () => void
  /** Index goes back to 0 whenever this changes (another level was opened). */
  resetKey: string
}

/**
 * Keyboard control of an open pick-a-folder menu (the player's folder row):
 * Up/Down/Home/End move a highlight, Enter picks it, Right drills into a
 * subfolder, Left/Backspace goes up, and typing letters jumps to the next row
 * whose name starts with them (a second identical letter cycles). Registered on
 * `window` in the capture phase so it runs before the player's own arrow-key
 * (previous/next) handler; only the keys it uses are swallowed.
 */
export function useMenuKeys(active: boolean, options: MenuKeysOptions): number {
  const [index, setIndex] = useState(0)
  const optionsRef = useRef(options)
  const indexRef = useRef(index)
  const typed = useRef({ text: '', at: 0 })

  useEffect(() => {
    optionsRef.current = options
    indexRef.current = index
  })

  useEffect(() => {
    setIndex(0)
  }, [options.resetKey])

  useEffect(() => {
    if (!active) {
      return
    }
    function move(next: number) {
      const { count } = optionsRef.current
      if (count <= 0) {
        return
      }
      const wrapped = (next + count) % count
      indexRef.current = wrapped
      setIndex(wrapped)
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.ctrlKey || event.altKey || event.metaKey || isTypingTarget(event.target) || modalCount() > 1) {
        return
      }
      const opts = optionsRef.current
      const current = indexRef.current
      let handled = true
      if (event.key === 'ArrowDown') {
        move(current + 1)
      } else if (event.key === 'ArrowUp') {
        move(current - 1)
      } else if (event.key === 'Home') {
        move(0)
      } else if (event.key === 'End') {
        move(opts.count - 1)
      } else if (event.key === 'Enter') {
        opts.onEnter(current)
      } else if (event.key === 'ArrowRight' && opts.onRight) {
        opts.onRight(current)
      } else if ((event.key === 'ArrowLeft' || event.key === 'Backspace') && opts.onLeft) {
        opts.onLeft()
      } else if (event.key.length === 1 && event.key !== ' ' && !/^\d$/.test(event.key)) {
        const now = Date.now()
        const buffer = now - typed.current.at > 900 ? event.key.toLowerCase() : typed.current.text + event.key.toLowerCase()
        typed.current = { text: buffer, at: now }
        const cycling = buffer.length > 1 && buffer.split('').every((char) => char === buffer[0])
        const needle = cycling ? buffer[0] : buffer
        // Start after the current row for a fresh/cycling letter, at it while the prefix grows.
        const start = buffer.length === 1 || cycling ? current + 1 : current
        for (let step = 0; step < opts.count; step += 1) {
          const candidate = (start + step) % opts.count
          const label = opts.labelOf(candidate)
          if (label !== null && label.toLowerCase().startsWith(needle)) {
            move(candidate)
            break
          }
        }
      } else {
        handled = false
      }
      if (handled) {
        event.preventDefault()
        event.stopPropagation()
      }
    }
    window.addEventListener('keydown', handleKeyDown, true)
    return () => window.removeEventListener('keydown', handleKeyDown, true)
  }, [active])

  return index
}
