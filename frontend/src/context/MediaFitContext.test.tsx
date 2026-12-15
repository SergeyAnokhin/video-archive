// @vitest-environment jsdom
import { cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { MediaFitProvider } from './MediaFitContext'

afterEach(() => {
  cleanup()
  window.localStorage.clear()
  delete document.documentElement.dataset.mediaFit
})

describe('MediaFitProvider', () => {
  it('F flips the fit mode on <html> and remembers it; typing in a field is ignored', () => {
    const { container } = render(
      <MediaFitProvider>
        <input />
      </MediaFitProvider>,
    )
    expect(document.documentElement.dataset.mediaFit).toBe('default')
    fireEvent.keyDown(document, { code: 'KeyF', key: 'f' })
    expect(document.documentElement.dataset.mediaFit).toBe('swapped')
    expect(window.localStorage.getItem('video-archive:media-fit-swapped')).toBe('true')

    fireEvent.keyDown(container.querySelector('input')!, { code: 'KeyF', key: 'f' })
    expect(document.documentElement.dataset.mediaFit).toBe('swapped')

    fireEvent.keyDown(document, { code: 'KeyF', key: 'f', ctrlKey: true }) // Ctrl+F is search
    expect(document.documentElement.dataset.mediaFit).toBe('swapped')

    fireEvent.keyDown(document, { code: 'KeyF', key: 'f' })
    expect(document.documentElement.dataset.mediaFit).toBe('default')
  })
})
