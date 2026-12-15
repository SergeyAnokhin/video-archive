// @vitest-environment jsdom
//
// Keyboard control of the favorite-folder row in the player / image viewer:
// digits open the Nth favorite (physical Digit keys, so AZERTY works), arrows
// and type-ahead pick a subfolder, Enter moves the file there.
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { FolderQuickActions } from './FolderQuickActions'

// The suite runs alongside heavy jobs on dev machines; don't flake on a slow first render.
configure({ asyncUtilTimeout: 5000 })

const moves: { url: string; body: { target_directory: string } }[] = []

beforeEach(() => {
  moves.length = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = decodeURIComponent(String(input))
      const json = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
      if (init?.method === 'POST') {
        moves.push({ url, body: JSON.parse(String(init.body)) })
        return json({})
      }
      if (url.includes('/favorites')) {
        return json({ favorites: [{ path: 'cats', name: 'cats' }, { path: 'Best', name: 'Best' }] })
      }
      if (url.includes('children?path=cats')) {
        return json({
          directories: [
            { path: 'cats/Alpha', name: 'Alpha', has_subdirectories: false },
            { path: 'cats/Bravo', name: 'Bravo', has_subdirectories: false },
            { path: 'cats/Charlie', name: 'Charlie', has_subdirectories: false },
          ],
        })
      }
      return json({ directories: [] })
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear() // recent-folder lists would reorder the menu rows
})

function press(init: KeyboardEventInit) {
  act(() => {
    window.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init }))
  })
}

describe('FolderQuickActions keyboard', () => {
  it('a digit moves at once into a favorite without subfolders', async () => {
    const onMoved = vi.fn()
    render(<FolderQuickActions fileId="f1" onMoved={onMoved} placement="up" keyboard />)
    await screen.findByText('Best')
    press({ code: 'Digit2', key: 'é' }) // French AZERTY: unshifted top row types "é"
    await waitFor(() => expect(onMoved).toHaveBeenCalled(), { timeout: 4000 })
    expect(moves[0].body.target_directory).toBe('Best')
  })

  it('a digit opens the menu; type-ahead + Enter pick a subfolder', async () => {
    const onMoved = vi.fn()
    render(<FolderQuickActions fileId="f1" onMoved={onMoved} placement="up" keyboard />)
    await screen.findByText('Best')
    press({ code: 'Digit1', key: '&' })
    await screen.findByText('Bravo')
    press({ key: 'c' })
    press({ key: 'Enter' })
    await waitFor(() => expect(onMoved).toHaveBeenCalled(), { timeout: 4000 })
    expect(moves[0].body.target_directory).toBe('cats/Charlie')
  })

  it('arrows move the highlight and Esc closes just the menu; keys are ignored without `keyboard`', async () => {
    const onMoved = vi.fn()
    const { rerender } = render(<FolderQuickActions fileId="f1" onMoved={onMoved} placement="up" keyboard />)
    await screen.findByText('Best')
    press({ code: 'Digit1', key: '&' })
    await screen.findByText('Alpha')
    press({ key: 'ArrowDown' })
    press({ key: 'ArrowDown' })
    press({ key: 'Enter' })
    await waitFor(() => expect(onMoved).toHaveBeenCalledTimes(1))
    expect(moves[0].body.target_directory).toBe('cats/Bravo')

    press({ code: 'Digit1', key: '&' })
    await screen.findByText('Alpha')
    fireEvent.keyDown(document, { code: 'Escape', key: 'Escape' })
    await waitFor(() => expect(screen.queryByText('Alpha')).toBeNull(), { timeout: 4000 })

    rerender(<FolderQuickActions fileId="f1" onMoved={onMoved} placement="up" />)
    press({ code: 'Digit2', key: 'é' })
    expect(moves).toHaveLength(1)
  })
})
