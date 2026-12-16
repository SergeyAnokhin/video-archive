// @vitest-environment jsdom
//
// The largest-files list keeps a file whose conversion just finished on screen
// (with its preserved original in test mode) until the screen is closed.
import { renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { FileEntry } from '../types/api'
import type { ConvertState, LargestFilesResponse, LargestMode } from '../utils/largestFiles'
import { useLargestFiles } from './useLargestFiles'

function file(id: string, size: number, extra: Partial<FileEntry> = {}): FileEntry {
  return { id, file_name: `${id}.mp4`, size_bytes: size, converted_at: null, is_original: false, ...extra } as FileEntry
}

const MODE: LargestMode = { kind: 'all', limit: 2 }
const NOT_CONVERTING = new Map<string, ConvertState>()
let requests: string[]
let respond: (url: URL) => LargestFilesResponse

function stubBackend() {
  requests = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'http://x')
      requests.push(url.search)
      return { ok: true, status: 200, json: async () => respond(url) } as Response
    }),
  )
}

const ids = (files?: FileEntry[]) => files?.map((f) => f.id)

afterEach(() => vi.unstubAllGlobals())

describe('useLargestFiles', () => {
  it('keeps a just-converted file at its slot with its original, and forgets it when the screen closes', async () => {
    stubBackend()
    const original = file('big', 9000, { file_name: 'big.original.mp4', is_original: true })
    const result = file('big-new', 90, { converted_at: 'now' })
    // Before: big is the largest; after a test-mode conversion it is a preserved original
    // beside a tiny new file, and other files took over the top.
    respond = (url) =>
      url.searchParams.has('keep')
        ? {
            total: 3,
            total_size_bytes: 0,
            files: [file('b', 500), file('c', 400)],
            kept: [{ head: 'big', files: [original, result] }],
          }
        : { total: 3, total_size_bytes: 0, files: [file('big', 9000), file('b', 500)], kept: [] }

    const { result: hook, rerender } = renderHook(
      ({ mode, tick, converting }) => useLargestFiles(mode, tick, converting),
      { initialProps: { mode: MODE as LargestMode | null, tick: 0, converting: NOT_CONVERTING } },
    )
    await waitFor(() => expect(ids(hook.current.list?.files)).toEqual(['big', 'b']))

    // A job starts on "big": the reload sees it working and starts watching it.
    rerender({ mode: MODE, tick: 0, converting: new Map([['big', 'running' as ConvertState]]) })
    await waitFor(() => expect(requests).toHaveLength(2))

    // The job ends: the next reload asks to keep "big" and pins the result at its old slot,
    // original and converted file side by side.
    rerender({ mode: MODE, tick: 1, converting: NOT_CONVERTING })
    await waitFor(() => expect(requests.at(-1)).toContain('keep=big'))
    await waitFor(() => expect(ids(hook.current.list?.files)).toEqual(['big', 'big-new', 'b', 'c']))
    expect([...(hook.current.list?.checkedIds ?? [])]).toEqual(['big-new'])

    // Closing the screen forgets it; reopening shows a plain list again.
    rerender({ mode: null, tick: 1, converting: NOT_CONVERTING })
    await waitFor(() => expect(hook.current.list).toBeNull())
    respond = () => ({ total: 3, total_size_bytes: 0, files: [file('b', 500), file('c', 400)], kept: [] })
    rerender({ mode: MODE, tick: 1, converting: NOT_CONVERTING })
    await waitFor(() => expect(ids(hook.current.list?.files)).toEqual(['b', 'c']))
    expect(requests.at(-1)).not.toContain('keep')
  })
})
