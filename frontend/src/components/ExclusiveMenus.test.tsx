// @vitest-environment jsdom
//
// Over the player only one pop-up may be open: opening another closes the
// first, and moving on to another file closes whatever is open.
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { FolderQuickActions } from './FolderQuickActions'
import { QuickTagAdd } from './QuickTagAdd'
import { UserDefinedTagButton } from './UserDefinedTagButton'

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = decodeURIComponent(String(input))
      const json = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
      if (url.includes('/favorites')) {
        return json({ favorites: [{ path: 'cats', name: 'cats' }] })
      }
      if (url.includes('children?path=cats')) {
        return json({ directories: [{ path: 'cats/Alpha', name: 'Alpha', has_subdirectories: false }] })
      }
      return json({ tags: [], directories: [], state: null })
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

function Screen({ fileId }: { fileId: string }) {
  return (
    <>
      <QuickTagAdd fileId={fileId} />
      <UserDefinedTagButton fileId={fileId} />
      <FolderQuickActions fileId={fileId} onMoved={vi.fn()} />
    </>
  )
}

const textboxes = () => screen.queryAllByRole('textbox').length

describe('exclusive pop-up menus', () => {
  it('opening a tag popover closes the other tag popover and the folder menu', async () => {
    render(<Screen fileId="f1" />)
    const folderButton = await screen.findByText('cats')

    const quick = screen.getByRole('button', { name: i18n.t('library.tagsAddButton') })
    const user = screen.getByRole('button', { name: i18n.t('library.userDefinedTagButton') })
    fireEvent.click(quick)
    expect(textboxes()).toBe(1)
    fireEvent.click(user) // the other tag popover replaces it
    expect(textboxes()).toBe(1)
    expect(screen.getByRole('button', { name: i18n.t('library.userDefinedTagButton') })).toBeTruthy()

    fireEvent.click(folderButton) // favorite with subfolders opens its menu
    await screen.findByText('Alpha')
    expect(textboxes()).toBe(0)
  })

  it('moving on to another file closes an open menu', async () => {
    const { rerender } = render(<Screen fileId="f1" />)
    const folderButton = await screen.findByText('cats')
    fireEvent.click(folderButton)
    await screen.findByText('Alpha')

    rerender(<Screen fileId="f2" />)
    expect(screen.queryByText('Alpha')).toBeNull()
  })
})
