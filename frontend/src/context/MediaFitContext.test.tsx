// @vitest-environment jsdom
import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { MediaFitProvider, usePlayerFitScope } from './MediaFitContext'

afterEach(() => {
  cleanup()
  window.localStorage.clear()
  delete document.documentElement.dataset.mediaFit
  delete document.documentElement.dataset.playerFit
})

function Player() {
  usePlayerFitScope()
  return null
}

const pressF = (target: Element | Document = document, init: KeyboardEventInit = {}) =>
  fireEvent.keyDown(target, { code: 'KeyF', key: 'f', ...init })

describe('MediaFitProvider', () => {
  it('F flips the preview fit on <html> and remembers it; typing in a field is ignored', () => {
    const { container } = render(
      <MediaFitProvider>
        <input />
      </MediaFitProvider>,
    )
    expect(document.documentElement.dataset.mediaFit).toBe('fit')
    pressF()
    expect(document.documentElement.dataset.mediaFit).toBe('fill')
    expect(window.localStorage.getItem('video-archive:media-fit-fill')).toBe('true')

    pressF(container.querySelector('input')!)
    expect(document.documentElement.dataset.mediaFit).toBe('fill')

    pressF(document, { ctrlKey: true }) // Ctrl+F is search
    expect(document.documentElement.dataset.mediaFit).toBe('fill')

    pressF()
    expect(document.documentElement.dataset.mediaFit).toBe('fit')
  })

  it('while the player is mounted F flips only the player fit, otherwise only the previews', () => {
    const { rerender } = render(
      <MediaFitProvider>
        <Player />
      </MediaFitProvider>,
    )
    pressF()
    expect(document.documentElement.dataset.playerFit).toBe('fill')
    expect(document.documentElement.dataset.mediaFit).toBe('fit')
    expect(window.localStorage.getItem('video-archive:player-fit-fill')).toBe('true')

    rerender(<MediaFitProvider>{null}</MediaFitProvider>)
    pressF()
    expect(document.documentElement.dataset.mediaFit).toBe('fill')
    expect(document.documentElement.dataset.playerFit).toBe('fill')
  })
})
