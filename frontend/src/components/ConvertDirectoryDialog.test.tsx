// @vitest-environment jsdom
//
// The directory convert/tag dialogs double as the group dialogs for the
// library's multi-select: with `fileIds` they start one job over exactly those
// files instead of a folder.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { ConvertDirectoryDialog } from './ConvertDirectoryDialog'
import { TagDirectoryDialog } from './TagDirectoryDialog'

const PROFILE = { id: 'p1', name: 'Std', is_default: true }

vi.mock('../context/ConversionProfilesContext', () => ({
  useConversionProfiles: () => ({ profiles: [PROFILE] }),
}))
let calls: { url: string; body: unknown }[] = []

beforeEach(() => {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'POST') {
        calls.push({ url, body: JSON.parse(String(init.body)) })
        return { ok: true, status: 200, json: async () => ({}) } as Response
      }
      return { ok: true, status: 200, json: async () => ({ profiles: [PROFILE] }) } as Response
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('group job dialogs', () => {
  it('convert posts the picked file ids to convert-files', async () => {
    const onStarted = vi.fn()
    render(<ConvertDirectoryDialog path="clips" fileIds={['a', 'b']} onClose={vi.fn()} onStarted={onStarted} />)
    fireEvent.click(screen.getByRole('button', { name: /Start|Начать/ }))
    await waitFor(() => expect(onStarted).toHaveBeenCalled())
    expect(calls).toHaveLength(1)
    expect(calls[0].url).toBe('/api/jobs/convert-files')
    expect(calls[0].body).toEqual({
      file_ids: ['a', 'b'],
      directory_paths: [],
      profile_id: 'p1',
      mode: 'production',
      execution: 'auto',
      skip_processed: true,
    })
  })

  it('tag posts the picked file ids to tag-files', async () => {
    const onStarted = vi.fn()
    render(<TagDirectoryDialog path="" fileIds={['a']} onClose={vi.fn()} onStarted={onStarted} />)
    fireEvent.click(screen.getByRole('button', { name: /Start|Начать/ }))
    await waitFor(() => expect(onStarted).toHaveBeenCalled())
    expect(calls[0].url).toBe('/api/jobs/tag-files')
    expect(calls[0].body).toEqual({ file_ids: ['a'], directory_paths: [], skip_processed: true })
  })

  it('selected folders go along as directory_paths, even with no files picked', async () => {
    const onStarted = vi.fn()
    render(<TagDirectoryDialog path="" fileIds={[]} directoryPaths={['clips', 'old']} onClose={vi.fn()} onStarted={onStarted} />)
    fireEvent.click(screen.getByRole('button', { name: /Start|Начать/ }))
    await waitFor(() => expect(onStarted).toHaveBeenCalled())
    expect(calls[0].url).toBe('/api/jobs/tag-files')
    expect(calls[0].body).toEqual({ file_ids: [], directory_paths: ['clips', 'old'], skip_processed: true })
  })

  it('without fileIds a folder job is still started', async () => {
    const onStarted = vi.fn()
    render(<TagDirectoryDialog path="clips" onClose={vi.fn()} onStarted={onStarted} />)
    fireEvent.click(screen.getByRole('button', { name: /Start|Начать/ }))
    await waitFor(() => expect(onStarted).toHaveBeenCalled())
    expect(calls[0].url).toBe('/api/jobs/tag-directory')
  })
})
