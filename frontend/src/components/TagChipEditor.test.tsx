// @vitest-environment jsdom
//
// AI-vocabulary add form: the optional description field is sent as
// `description` on POST /api/tags; without the prop (user-defined pool) there
// is no such field and no `description` in the body.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { TagChipEditor } from './TagChipEditor'

let posted: Record<string, unknown> | null = null

beforeEach(() => {
  posted = null
  vi.stubGlobal(
    'fetch',
    vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      posted = JSON.parse(String(init?.body))
      return { ok: true, status: 200, json: async () => ({}) } as Response
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function renderEditor(descriptionPlaceholderText?: string) {
  render(
    <TagChipEditor
      tags={[]}
      onChanged={async () => {}}
      hintText="hint"
      emptyText="empty"
      placeholderText="name"
      descriptionPlaceholderText={descriptionPlaceholderText}
      moveTo="user"
    />,
  )
}

describe('TagChipEditor add form', () => {
  it('sends the typed description along with the name', async () => {
    renderEditor('desc')
    fireEvent.change(screen.getByPlaceholderText('name'), { target: { value: 'Pov' } })
    fireEvent.change(screen.getByPlaceholderText('desc'), { target: { value: '  shot from the first person  ' } })
    fireEvent.keyDown(screen.getByPlaceholderText('desc'), { key: 'Enter' })

    await waitFor(() => expect(posted).not.toBeNull())
    expect(posted).toEqual({ display_name: 'Pov', description: 'shot from the first person' })
    await waitFor(() => expect((screen.getByPlaceholderText('desc') as HTMLInputElement).value).toBe(''))
  })

  it('omits an empty description', async () => {
    renderEditor('desc')
    fireEvent.change(screen.getByPlaceholderText('name'), { target: { value: 'Pov' } })
    fireEvent.keyDown(screen.getByPlaceholderText('name'), { key: 'Enter' })

    await waitFor(() => expect(posted).not.toBeNull())
    expect(posted).toEqual({ display_name: 'Pov' })
  })

  it('has no description field without the prop', () => {
    renderEditor()
    expect(screen.queryByPlaceholderText('desc')).toBeNull()
  })
})
