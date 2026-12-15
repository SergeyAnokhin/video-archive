// @vitest-environment jsdom
//
// The Largest files screen: rows come from `GET /api/largest-files`, the type
// filter re-queries in place, Convert… receives exactly the selected videos, Del
// trashes the selection, and the list reloads by itself when a convert job
// starts/progresses/ends (jobs are polled by JobsContext, so no manual refresh).
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { JobSummary } from '../types/api'
import type { LargestFile, LargestFilesResponse } from '../utils/largestFiles'
import { LargestFilesView } from './LargestFilesView'

let jobsState: JobSummary[] = []
vi.mock('../context/JobsContext', () => ({
  useJobs: () => ({
    jobs: jobsState,
    activeJob: null,
    activeJobItems: [],
    jobItemsById: {},
    refresh: async () => undefined,
  }),
}))
vi.mock('./ConvertDirectoryDialog', () => ({
  ConvertDirectoryDialog: (props: { fileIds?: string[] }) => <div data-testid="convert-dialog">{(props.fileIds ?? []).join(',')}</div>,
}))
vi.mock('./FileTuneModal', () => ({ FileTuneModal: () => null }))
vi.mock('./ImageTuneModal', () => ({ ImageTuneModal: () => null }))

function file(id: string, size: number, kind: 'video' | 'image'): LargestFile {
  return {
    id,
    file_name: `${id}.${kind === 'video' ? 'mp4' : 'jpg'}`,
    relative_path: `cam/${id}.${kind === 'video' ? 'mp4' : 'jpg'}`,
    extension: kind === 'video' ? 'mp4' : 'jpg',
    size_bytes: size,
    modified_at: null,
    is_video_supported: kind === 'video',
    is_image_supported: kind === 'image',
    has_preview_asset: false,
    converted_at: null,
    tagged_at: null,
    is_variant: false,
    is_original: false,
    duration_seconds: kind === 'video' ? 60 : null,
    width: 1920,
    height: 1080,
    video_codec: kind === 'video' ? 'h264' : null,
  }
}

let library: LargestFile[]
let calls: { method: string; url: string }[]

function respond(kindFilter: string): LargestFilesResponse {
  const rows = library
    .filter((f) => kindFilter === 'all' || (kindFilter === 'video' ? f.is_video_supported : f.is_image_supported))
    .sort((a, b) => b.size_bytes - a.size_bytes)
  return { total: rows.length, total_size_bytes: rows.reduce((sum, f) => sum + f.size_bytes, 0), files: rows }
}

function mockBackend() {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = init?.method ?? 'GET'
      calls.push({ method, url })
      let body: unknown = { ok: true }
      if (url.startsWith('/api/largest-files')) {
        body = respond(new URL(url, 'http://x').searchParams.get('kind') ?? 'all')
      } else if (method === 'DELETE') {
        library = library.filter((f) => !url.endsWith(`/${f.id}`))
      }
      return { ok: true, status: 200, json: async () => body } as Response
    }),
  )
}

const listCalls = () => calls.filter((c) => c.url.startsWith('/api/largest-files')).map((c) => c.url)
const names = () => screen.getAllByText(/\.(mp4|jpg)$/).map((el) => el.textContent)

function job(id: string, status: JobSummary['status']): JobSummary {
  return { id, job_type: 'convert', status } as JobSummary
}

function press(code: string, init: KeyboardEventInit = {}) {
  act(() => {
    document.dispatchEvent(new KeyboardEvent('keydown', { code, bubbles: true, cancelable: true, ...init }))
  })
}

async function renderView() {
  mockBackend()
  const view = render(<LargestFilesView onClose={() => undefined} />)
  await waitFor(() => expect(screen.getAllByText(/\.(mp4|jpg)$/).length).toBeGreaterThan(0))
  return view
}

describe('LargestFilesView', () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn() // not implemented by jsdom
    jobsState = []
    library = [file('small', 100, 'video'), file('huge', 9000, 'video'), file('photo', 5000, 'image')]
  })
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('lists files biggest first and re-queries when the type filter changes', async () => {
    await renderView()
    expect(names()).toEqual(['huge.mp4', 'photo.jpg', 'small.mp4'])

    fireEvent.click(screen.getByRole('button', { name: /Photos only|Только фото/ }))
    await waitFor(() => expect(listCalls().at(-1)).toContain('kind=image'))
    await waitFor(() => expect(names()).toEqual(['photo.jpg']))
  })

  it('passes only the selected videos to Convert…', async () => {
    await renderView()
    fireEvent.click(screen.getByText('huge.mp4'))
    fireEvent.click(screen.getByText('photo.jpg'), { ctrlKey: true })
    fireEvent.click(screen.getByRole('button', { name: /Convert…|Конвертировать…/ }))
    expect(screen.getByTestId('convert-dialog').textContent).toBe('huge')
  })

  it('Del trashes the selection without asking, then reloads the list', async () => {
    await renderView()
    fireEvent.click(screen.getByText('huge.mp4'))
    const confirm = vi.spyOn(window, 'confirm')
    press('Delete')
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/files/huge')).toBe(true))
    await waitFor(() => expect(names()).toEqual(['photo.jpg', 'small.mp4']))
    expect(confirm).not.toHaveBeenCalled()
  })

  it('reloads on its own when a convert job starts and again when it finishes', async () => {
    const view = await renderView()
    const before = listCalls().length

    // A conversion shrinks huge.mp4 while the job runs...
    jobsState = [job('j1', 'running')]
    view.rerender(<LargestFilesView onClose={() => undefined} />)
    await waitFor(() => expect(listCalls().length).toBe(before + 1))

    library = library.map((f) => (f.id === 'huge' ? { ...f, size_bytes: 50 } : f))
    jobsState = [job('j1', 'completed')]
    view.rerender(<LargestFilesView onClose={() => undefined} />)
    await waitFor(() => expect(names()).toEqual(['photo.jpg', 'small.mp4', 'huge.mp4']))
    expect(listCalls().length).toBe(before + 2)
  })

  it('does not reload for jobs that cannot change a file size', async () => {
    const view = await renderView()
    const before = listCalls().length
    jobsState = [{ id: 'p1', job_type: 'preview', status: 'running' } as JobSummary]
    view.rerender(<LargestFilesView onClose={() => undefined} />)
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(listCalls().length).toBe(before)
  })
})
