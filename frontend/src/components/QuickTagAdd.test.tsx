// @vitest-environment jsdom
//
// The playback screen's tag popover (QuickTagAdd): it lists what is already on
// the file (user-defined tags excluded -- they have their own button), lets
// each be removed, and runs the default model in the background through the
// "tag with AI" button, signalling a finished run with a dot on the toggle.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { FileTagAssignment, QuickTagState } from '../types/api'
import { QuickTagAdd } from './QuickTagAdd'

function jsonResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as Response
}

function fileTag(id: string, name: string, extra: Partial<FileTagAssignment> = {}): FileTagAssignment {
  return {
    tag_id: id,
    display_name: name,
    color: '#336699',
    score: 100,
    provider_name: 'manual',
    model_name: null,
    assigned_at: '2026-01-01T00:00:00Z',
    is_user_defined: false,
    is_ai_vocabulary: true,
    ...extra,
  }
}

const IDLE: QuickTagState = {
  status: 'idle', unseen: false, tag_count: 0, error: null, provider_type: null, model_name: null,
}

function mockBackend(opts: { tags: FileTagAssignment[]; quick: QuickTagState; used?: unknown[] }) {
  const calls: string[] = []
  let quick = opts.quick
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    const key = `${init?.method ?? 'GET'} ${url.split('?')[0]}`
    calls.push(key)
    switch (key) {
      case 'GET /api/files/f1/tags':
        return jsonResponse({ tags: opts.tags })
      case 'GET /api/files/f1/quick-tag':
        return jsonResponse(quick)
      case 'POST /api/files/f1/quick-tag':
        quick = { ...IDLE, status: 'running', model_name: 'model-a' }
        return jsonResponse(quick)
      case 'POST /api/files/f1/quick-tag/seen':
        return jsonResponse({ ...quick, unseen: false })
      case 'GET /api/tags/used':
        return jsonResponse({ tags: opts.used ?? [] })
      case 'DELETE /api/files/f1/tags/t1':
        return jsonResponse({ deleted: true })
      default:
        throw new Error(`Unhandled fetch in test: ${key}`)
    }
  })
  vi.stubGlobal('fetch', fetchMock)
  return calls
}

describe('QuickTagAdd', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('lists the file\'s own tags (not user-defined ones) and removes one on click', async () => {
    const calls = mockBackend({
      tags: [fileTag('t1', 'Beach'), fileTag('t2', 'Rewatch', { is_user_defined: true })],
      quick: IDLE,
    })
    render(<QuickTagAdd fileId="f1" />)

    fireEvent.click(screen.getByRole('button', { name: /add tag|добавить тег/i }))

    await screen.findByText('Beach')
    expect(screen.queryByText('Rewatch')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /remove tag|удалить тег/i }))
    await waitFor(() => expect(screen.queryByText('Beach')).toBeNull())
    expect(calls).toContain('DELETE /api/files/f1/tags/t1')
  })

  it('does not suggest user-defined tags (they have their own button)', async () => {
    const pool = [
      { ...fileTag('t3', 'Sunset'), id: 't3' },
      { ...fileTag('t4', 'Rewatch', { is_user_defined: true, is_ai_vocabulary: false }), id: 't4' },
    ]
    mockBackend({ tags: [], quick: IDLE, used: pool })
    render(<QuickTagAdd fileId="f1" />)
    fireEvent.click(screen.getByRole('button', { name: /add tag|добавить тег/i }))

    await screen.findByText('Sunset')
    expect(screen.queryByText('Rewatch')).toBeNull()
  })

  it('starts the AI run in the background and shows it as running', async () => {
    const calls = mockBackend({ tags: [], quick: IDLE })
    render(<QuickTagAdd fileId="f1" />)
    fireEvent.click(screen.getByRole('button', { name: /add tag|добавить тег/i }))

    fireEvent.click(await screen.findByRole('button', { name: /tag with ai|определить теги/i }))

    await screen.findByText(/analysing|анализирует/i)
    expect(calls).toContain('POST /api/files/f1/quick-tag')
    expect(screen.getByRole('button', { name: /analysing|анализирует/i })).toHaveProperty('disabled', true)
  })

  it('A starts the AI run with the popover closed; the dot turns amber', async () => {
    const calls = mockBackend({ tags: [], quick: IDLE })
    const { container } = render(<QuickTagAdd fileId="f1" />)
    await waitFor(() => expect(calls).toContain('GET /api/files/f1/quick-tag'))

    fireEvent.keyDown(document.body, { code: 'KeyA', key: 'a' })

    await waitFor(() => expect(calls).toContain('POST /api/files/f1/quick-tag'))
    await waitFor(() => expect(container.querySelector('.quick-tag-add__dot--running')).not.toBeNull())

    // A second press while the run is going does not start another one.
    fireEvent.keyDown(document.body, { code: 'KeyA', key: 'a' })
    expect(calls.filter((call) => call === 'POST /api/files/f1/quick-tag')).toHaveLength(1)
  })

  it('in the popover text field plain A types, Alt+A starts the run', async () => {
    const calls = mockBackend({ tags: [], quick: IDLE })
    render(<QuickTagAdd fileId="f1" />)
    fireEvent.click(screen.getByRole('button', { name: /add tag|добавить тег/i }))
    const input = await screen.findByRole('textbox')

    fireEvent.keyDown(input, { code: 'KeyA', key: 'a' })
    expect(calls).not.toContain('POST /api/files/f1/quick-tag')

    fireEvent.keyDown(input, { code: 'KeyA', key: 'a', altKey: true })
    await waitFor(() => expect(calls).toContain('POST /api/files/f1/quick-tag'))
  })

  it('shows a green dot for an unseen finished run and clears it once the popover opens', async () => {
    const calls = mockBackend({
      tags: [],
      quick: { ...IDLE, status: 'done', unseen: true, tag_count: 3, model_name: 'model-a' },
    })
    const { container } = render(<QuickTagAdd fileId="f1" />)

    await waitFor(() => expect(container.querySelector('.quick-tag-add__dot--ready')).not.toBeNull())

    fireEvent.click(screen.getByRole('button', { name: /add tag|добавить тег/i }))

    await waitFor(() => expect(calls).toContain('POST /api/files/f1/quick-tag/seen'))
    await screen.findByText(/3/)
    expect(container.querySelector('.quick-tag-add__dot')).toBeNull()
  })
})
