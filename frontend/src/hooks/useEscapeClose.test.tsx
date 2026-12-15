// @vitest-environment jsdom
//
// Esc closes only the topmost dialog, so a dialog opened over another (the
// info panel -> Move) does not take the one underneath down with it.
import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { hasEscapeHandlers, useEscapeClose } from './useEscapeClose'

function Dialog({ onClose }: { onClose: () => void }) {
  useEscapeClose(onClose)
  return <div role="dialog" />
}

function pressEscape() {
  fireEvent.keyDown(document, { code: 'Escape', key: 'Escape' })
}

describe('useEscapeClose', () => {
  afterEach(() => cleanup())

  it('closes only the topmost of two stacked dialogs', () => {
    const lower = vi.fn()
    const upper = vi.fn()
    render(
      <>
        <Dialog onClose={lower} />
        <Dialog onClose={upper} />
      </>,
    )
    pressEscape()
    expect(upper).toHaveBeenCalledTimes(1)
    expect(lower).not.toHaveBeenCalled()
  })

  it('hands Esc back to the dialog underneath once the upper one is gone', () => {
    const lower = vi.fn()
    const upper = vi.fn()
    const { rerender } = render(
      <>
        <Dialog onClose={lower} />
        <Dialog onClose={upper} />
      </>,
    )
    rerender(<Dialog onClose={lower} />)
    pressEscape()
    expect(lower).toHaveBeenCalledTimes(1)
  })

  it('ignores a key already handled by a field (defaultPrevented) and other keys', () => {
    const close = vi.fn()
    render(<Dialog onClose={close} />)
    fireEvent.keyDown(document, { code: 'Enter', key: 'Enter' })
    const handled = new KeyboardEvent('keydown', { code: 'Escape', cancelable: true })
    handled.preventDefault()
    document.dispatchEvent(handled)
    expect(close).not.toHaveBeenCalled()
  })

  it('always calls the latest onClose and unregisters on unmount', () => {
    const first = vi.fn()
    const second = vi.fn()
    const { rerender, unmount } = render(<Dialog onClose={first} />)
    rerender(<Dialog onClose={second} />)
    pressEscape()
    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledTimes(1)
    expect(hasEscapeHandlers()).toBe(true)
    unmount()
    expect(hasEscapeHandlers()).toBe(false)
  })
})
