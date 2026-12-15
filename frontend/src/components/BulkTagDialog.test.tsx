// @vitest-environment jsdom
//
// Group tag dialog: "add" keeps what is there, "replace" removes the ticked
// kinds (AI / manual are independent) before adding -- what is sent is the
// whole contract with POST /api/files/bulk-tags.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { TagsProvider } from '../context/TagsContext'
import { BulkTagDialog } from './BulkTagDialog'

const TAGS = [
  { id: 't1', tag_key: 'beach', display_name: 'beach', is_active: true, is_ai_vocabulary: true, is_user_defined: false, sort_order: 0, color: '#336699', created_at: '', updated_at: '' },
]

const USER_TAGS = [
  { id: 'u1', tag_key: 'rewatch', display_name: 'Rewatch', is_active: true, is_ai_vocabulary: false, is_user_defined: true, sort_order: 0, color: '#993366', created_at: '', updated_at: '' },
]

let posted: unknown = null

beforeEach(() => {
  posted = null
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/api/files/bulk-tags')) {
        posted = JSON.parse(String(init?.body))
        return { ok: true, status: 200, json: async () => ({ updated: 2, skipped: 0 }) } as Response
      }
      if (url.includes('category=user')) {
        return { ok: true, status: 200, json: async () => ({ tags: USER_TAGS }) } as Response
      }
      return { ok: true, status: 200, json: async () => ({ tags: TAGS }) } as Response
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function setup() {
  const onClose = vi.fn()
  const onDone = vi.fn()
  render(
    <TagsProvider>
      <BulkTagDialog fileIds={['f1', 'f2']} onClose={onClose} onDone={onDone} />
    </TagsProvider>,
  )
  return { onClose, onDone }
}

describe('BulkTagDialog', () => {
  it('Apply is disabled until there is something to do', async () => {
    setup()
    const apply = screen.getByRole('button', { name: /Применить|Apply/ })
    expect((apply as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'sunset' } })
    fireEvent.keyDown(screen.getAllByRole('textbox')[0], { key: 'Enter' })
    expect((apply as HTMLButtonElement).disabled).toBe(false)
  })

  it('adds a typed tag to the existing ones (remove: none)', async () => {
    const { onDone, onClose } = setup()
    fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'sunset' } })
    fireEvent.keyDown(screen.getAllByRole('textbox')[0], { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /Применить|Apply/ }))
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    expect(posted).toEqual({
      file_ids: ['f1', 'f2'], add_tag_ids: [], add_names: ['sunset'], remove: 'none',
      add_user_tag_ids: [], add_user_names: [], remove_user_defined: false,
    })
    expect(onClose).toHaveBeenCalled()
  })

  it('replace removes only the ticked kinds', async () => {
    setup()
    await screen.findByText('beach') // the vocabulary has loaded
    const radios = screen.getAllByRole('radio')
    fireEvent.click(radios[1]) // replace
    const [ai, manual] = screen.getAllByRole('checkbox')
    fireEvent.click(manual) // keep manual tags, replace AI ones only
    expect((ai as HTMLInputElement).checked).toBe(true)
    fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'Beach' } }) // matches the existing tag
    fireEvent.keyDown(screen.getAllByRole('textbox')[0], { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /Применить|Apply/ }))
    await waitFor(() => expect(posted).not.toBeNull())
    expect(posted).toEqual({
      file_ids: ['f1', 'f2'], add_tag_ids: ['t1'], add_names: [], remove: 'ai',
      add_user_tag_ids: [], add_user_names: [], remove_user_defined: false,
    })
  })

  it('"My tags" has its own add / replace and picks from the user-defined pool', async () => {
    setup()
    fireEvent.click(await screen.findByText('Rewatch')) // suggestion from the user-defined pool
    fireEvent.click(screen.getAllByRole('radio')[3]) // user-defined: replace
    const userInput = screen.getAllByRole('textbox')[1]
    fireEvent.change(userInput, { target: { value: 'Cozy' } })
    fireEvent.keyDown(userInput, { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: /Применить|Apply/ }))
    await waitFor(() => expect(posted).not.toBeNull())
    expect(posted).toEqual({
      file_ids: ['f1', 'f2'], add_tag_ids: [], add_names: [], remove: 'none',
      add_user_tag_ids: ['u1'], add_user_names: ['Cozy'], remove_user_defined: true,
    })
  })
})
