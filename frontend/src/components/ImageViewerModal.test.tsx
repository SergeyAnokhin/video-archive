// @vitest-environment jsdom
//
// Keyboard shortcuts of the full-screen viewer (the player shares the same
// wiring): Esc closes, arrows walk the list, Del deletes at once,
// Alt+Enter opens the info card, T/U open the two tag popovers -- and none of
// the plain keys fire while a tag field has focus. Tooltips carry the key.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { FileEntry } from '../types/api'
import { ImageViewerModal } from './ImageViewerModal'

const FILE = { id: 'f1', file_name: 'pic.jpg' } as FileEntry

function setup() {
  const props = {
    file: FILE,
    onClose: vi.fn(),
    onOpenInfo: vi.fn(),
    onDelete: vi.fn(),
    onPrev: vi.fn(),
    onNext: vi.fn(),
    hasPrev: true,
    hasNext: true,
  }
  render(<ImageViewerModal {...props} />)
  return props
}

function press(code: string, init: KeyboardEventInit = {}) {
  fireEvent.keyDown(document, { code, key: code, ...init })
}

describe('ImageViewerModal keyboard', () => {
  beforeEach(() => {
    // Tag popovers poll the backend; a failing fetch is silently ignored (tryApi).
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new Error('offline'))))
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('Esc closes; arrows go to prev/next', () => {
    const p = setup()
    press('ArrowLeft')
    press('ArrowRight')
    expect(p.onPrev).toHaveBeenCalledTimes(1)
    expect(p.onNext).toHaveBeenCalledTimes(1)
    press('Escape')
    expect(p.onClose).toHaveBeenCalledTimes(1)
  })

  it('Esc that closes the viewer is marked handled, so the library does not also go up a folder', () => {
    setup()
    expect(fireEvent.keyDown(document, { code: 'Escape', key: 'Escape' })).toBe(false)
  })

  it('Del deletes at once, without asking (the file goes to the trash)', () => {
    const p = setup()
    const confirm = vi.spyOn(window, 'confirm')
    press('Delete')
    expect(confirm).not.toHaveBeenCalled()
    expect(p.onDelete).toHaveBeenCalledTimes(1)
  })

  it('Alt+Enter opens the info card; plain Enter does not', () => {
    const p = setup()
    press('Enter')
    expect(p.onOpenInfo).not.toHaveBeenCalled()
    press('Enter', { altKey: true })
    expect(p.onOpenInfo).toHaveBeenCalledTimes(1)
  })

  it('T and U toggle the tag popovers, one at a time', () => {
    setup()
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
    press('KeyT')
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
    press('KeyU')
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
    press('KeyU')
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
  })

  it('T and U keydowns are cancelled, so the letter is not typed into the popover field they open', () => {
    setup()
    // fireEvent returns false when the event was preventDefault()-ed.
    expect(fireEvent.keyDown(document, { code: 'KeyT', key: 't' })).toBe(false)
    expect(fireEvent.keyDown(document, { code: 'KeyU', key: 'u' })).toBe(false)
  })

  it('Esc closes an open tag popover first and the viewer only on the next press', () => {
    const p = setup()
    press('KeyT')
    expect(screen.getAllByRole('textbox')).toHaveLength(1)
    press('Escape')
    expect(screen.queryAllByRole('textbox')).toHaveLength(0)
    expect(p.onClose).not.toHaveBeenCalled()
    press('Escape')
    expect(p.onClose).toHaveBeenCalledTimes(1)
  })

  it('plain keys are typing while a text field has focus', () => {
    const p = setup()
    press('KeyT')
    const input = screen.getByRole('textbox')
    input.focus()
    fireEvent.keyDown(input, { code: 'ArrowRight', key: 'ArrowRight' })
    fireEvent.keyDown(input, { code: 'Delete', key: 'Delete' })
    expect(p.onNext).not.toHaveBeenCalled()
    expect(p.onDelete).not.toHaveBeenCalled()
  })

  it('shows the shortcut in each button tooltip', () => {
    setup()
    expect(screen.getAllByTitle(/\(Del\)$/).length).toBeGreaterThan(0)
    expect(screen.getAllByTitle(/\(Alt\+Enter\)$/)).toHaveLength(1)
    expect(screen.getAllByTitle(/\(Esc\)$/)).toHaveLength(1)
    expect(screen.getAllByTitle(/\(←\)$/).length).toBeGreaterThan(0)
    expect(screen.getAllByTitle(/\(→\)$/).length).toBeGreaterThan(0)
    expect(screen.getAllByTitle(/\(T\)$/)).toHaveLength(1)
    expect(screen.getAllByTitle(/\(U\)$/)).toHaveLength(1)
  })
})
