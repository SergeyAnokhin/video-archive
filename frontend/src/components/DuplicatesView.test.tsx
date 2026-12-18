// @vitest-environment jsdom
//
// The Duplicates screen: pairs come from `GET /api/duplicates`, the copy worth
// keeping goes on the left, the threshold slider filters on the client, and the
// keys (Ctrl+Shift+←/→, Del, N) trash / dismiss without any confirmation.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { DuplicatePair, DuplicateSide, DuplicatesResponse } from '../utils/duplicates'
import { DuplicatesView } from './DuplicatesView'

vi.mock('../context/JobsContext', () => ({
  useJobs: () => ({ jobs: [], activeJob: null, activeJobItems: [], jobItemsById: {}, refresh: async () => undefined }),
}))

function side(id: string, extra: Partial<DuplicateSide> = {}): DuplicateSide {
  return {
    id,
    relative_path: `folder/${id}.jpg`,
    file_name: `${id}.jpg`,
    kind: 'image',
    is_video_supported: false,
    is_image_supported: true,
    size_bytes: 1_000_000,
    width: 1000,
    height: 1000,
    duration_seconds: null,
    has_preview_asset: false,
    preview_generated_at: null,
    in_favorite: false,
    ...extra,
  }
}

function pair(a: DuplicateSide, b: DuplicateSide, similarity: number, exact = false): DuplicatePair {
  return { similarity, exact, a, b }
}

const RUN = {
  job_id: 'j1',
  scope_path: '',
  kinds: ['video', 'image'],
  compared_files: 12,
  skipped_without_signature: 0,
  finished_at: '2026-12-15T10:00:00Z',
}

let calls: { method: string; url: string; body?: unknown }[]

function mockBackend(response: DuplicatesResponse, jobs: unknown[] = []) {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = init?.method ?? 'GET'
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
      let body: unknown = { ok: true }
      if (url === '/api/duplicates' && method === 'GET') body = response
      else if (url.startsWith('/api/jobs?')) body = { jobs }
      else if (url === '/api/jobs/duplicates') body = { id: 'job-1' }
      return { ok: true, status: 200, json: async () => body } as Response
    }),
  )
}

async function renderView(response: DuplicatesResponse, jobs: unknown[] = []) {
  mockBackend(response, jobs)
  render(<DuplicatesView path="" onClose={() => undefined} onHome={() => undefined} />)
  await screen.findAllByText(/\.jpg$/)
}

function press(code: string, init: KeyboardEventInit = {}) {
  act(() => {
    document.dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true, ...init }))
  })
}

describe('DuplicatesView', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('puts the better copy on the left and marks it "Keep"', async () => {
    // b is the larger picture, so it is swapped to the left.
    await renderView({
      run: RUN,
      pairs: [pair(side('small', { width: 500, height: 500 }), side('big', { width: 2000, height: 1500 }), 92)],
    })
    const names = screen.getAllByText(/\.jpg$/).map((el) => el.textContent)
    expect(names.slice(0, 2)).toEqual(['big.jpg', 'small.jpg'])
    expect(screen.getAllByText(/^Keep$|^Оставить$/)).toHaveLength(1)
    expect(screen.getByText('92%')).toBeTruthy()
  })

  it('shows an exact copy as 100% with its badge', async () => {
    await renderView({ run: RUN, pairs: [pair(side('a'), side('b'), 100, true)] })
    expect(screen.getByText('100%')).toBeTruthy()
    expect(screen.getByText(/Exact copy|Точная копия/)).toBeTruthy()
  })

  it('hides pairs below the similarity slider', async () => {
    await renderView({ run: RUN, pairs: [pair(side('a'), side('b'), 95), pair(side('c'), side('d'), 78)] })
    expect(screen.getByText('95%')).toBeTruthy()
    expect(screen.queryByText('78%')).toBeNull() // below the default 85%

    fireEvent.change(screen.getByRole('slider'), { target: { value: '70' } })
    expect(screen.getByText('78%')).toBeTruthy()
  })

  it('Ctrl+Shift+→ trashes the right file at once and drops its pairs', async () => {
    await renderView({
      run: RUN,
      pairs: [
        pair(side('a', { size_bytes: 900 }), side('b', { size_bytes: 100 }), 95),
        pair(side('b', { size_bytes: 100 }), side('c', { size_bytes: 50 }), 90),
      ],
    })
    const confirm = vi.spyOn(window, 'confirm')
    press('ArrowRight', { ctrlKey: true, shiftKey: true })
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/files/b')).toBe(true))
    expect(confirm).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryAllByText('b.jpg')).toHaveLength(0))
  })

  it('Del trashes the copy that is not recommended; N dismisses the pair', async () => {
    await renderView({
      run: RUN,
      pairs: [
        pair(side('keep', { size_bytes: 9_000_000 }), side('loser', { size_bytes: 100 }), 95),
        pair(side('x'), side('y'), 90),
      ],
    })
    press('Delete')
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/files/loser')).toBe(true))
    await waitFor(() => expect(screen.queryByText('loser.jpg')).toBeNull())

    press('KeyN')
    await waitFor(() => expect(calls.some((c) => c.url === '/api/duplicates/dismiss')).toBe(true))
    expect(calls.find((c) => c.url === '/api/duplicates/dismiss')?.body).toEqual({ file_a_id: 'x', file_b_id: 'y' })
  })

  it('does not guess on Del when nothing tells the copies apart', async () => {
    await renderView({ run: RUN, pairs: [pair(side('x'), side('y'), 90)] })
    press('Delete')
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false)
  })

  it('starts a whole-source search on its own when nothing was ever searched, and says to wait', async () => {
    mockBackend({ run: null, pairs: [] })
    render(<DuplicatesView path="some/folder" onClose={() => undefined} onHome={() => undefined} />)

    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.url === '/api/jobs/duplicates')).toBe(true))
    expect(calls.find((c) => c.url === '/api/jobs/duplicates')?.body).toEqual({ path: '', kinds: ['video', 'image'] })
    expect(await screen.findByText(/Starting the search|Запускаю поиск/)).toBeTruthy()
    expect(screen.queryByText(/Press “Find”|Нажмите «Найти»/)).toBeNull()
  })

  it('does not start anything when a result already exists, and offers to run again', async () => {
    await renderView({ run: RUN, pairs: [pair(side('a'), side('b'), 95)] })
    expect(calls.some((c) => c.method === 'POST')).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: /Run again|Запустить заново/ }))
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.url === '/api/jobs/duplicates')).toBe(true))
  })

  it('follows a search that is already running instead of starting another', async () => {
    mockBackend({ run: null, pairs: [] }, [
      { id: 'running-1', job_type: 'duplicates', status: 'running', created_at: '2026-12-15T11:00:00Z', parameters: {} },
    ])
    render(<DuplicatesView path="" onClose={() => undefined} onHome={() => undefined} />)

    await waitFor(() => expect(calls.some((c) => c.url === '/api/duplicates')).toBe(true))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(calls.some((c) => c.method === 'POST')).toBe(false)
  })

  it('offers to continue an interrupted search with the same parameters', async () => {
    mockBackend({ run: null, pairs: [] }, [
      {
        id: 'failed-1',
        job_type: 'duplicates',
        status: 'failed',
        created_at: '2026-12-15T11:00:00Z',
        summary_message: 'Interrupted: the backend restarted while this job was running.',
        parameters: { path: 'x', kinds: ['image'] },
      },
    ])
    render(<DuplicatesView path="" onClose={() => undefined} onHome={() => undefined} />)

    const button = await screen.findByRole('button', { name: /^Continue$|^Продолжить$/ })
    expect(calls.some((c) => c.method === 'POST')).toBe(false) // no silent restart loop
    fireEvent.click(button)

    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.url === '/api/jobs/duplicates')).toBe(true))
    expect(calls.find((c) => c.url === '/api/jobs/duplicates')?.body).toEqual({ path: 'x', kinds: ['image'] })
  })
})
