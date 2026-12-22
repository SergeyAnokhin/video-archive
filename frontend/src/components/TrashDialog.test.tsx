// @vitest-environment jsdom
//
// Trash: a restore onto an existing file opens the side-by-side comparison
// instead of failing; "Restore and replace" / "Keep both" retry with the choice.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import { TrashDialog } from './TrashDialog'

vi.mock('./TunePreviewCompare', () => ({
  TunePreviewCompare: ({ tiles }: { tiles: { key: string; src: string | null }[] }) => (
    <div data-testid="compare">{tiles.map((tile) => `${tile.key}:${tile.src}`).join('|')}</div>
  ),
}))

const ITEM = {
  id: 't1', original_relative_path: 'clips/movie.avi', file_name: 'movie.avi', size_bytes: 9_000_000,
  is_video: true, trashed_at: new Date().toISOString(), reason: 'converted',
  replaced_by_relative_path: 'clips/movie.mp4',
}

function json(status: number, body: unknown): Response {
  return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) } as Response
}

let restoreBodies: unknown[]

beforeEach(() => {
  restoreBodies = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    const key = `${init?.method ?? 'GET'} ${url.split('?')[0]}`
    switch (key) {
      case 'GET /api/trash':
        return json(200, { items: [ITEM], retention_days: 30 })
      case 'GET /api/trash/t1/media-info':
        return json(200, { size_bytes: 9_000_000, width: 1920, height: 1080, video_codec: 'h264', bit_rate: 8_000_000, duration: 60 })
      case 'GET /api/files/f9/media-info':
        return json(200, { width: 1280, height: 720, video_codec: 'hevc', bit_rate: 2_000_000, duration: 60 })
      case 'POST /api/trash/t1/restore': {
        const body = init?.body ? JSON.parse(init.body as string) : null
        restoreBodies.push(body)
        if (!body) {
          return json(409, { detail: { error: { code: 'destination_collision', message: 'exists', existing_file_id: 'f9', existing_relative_path: 'clips/movie.mp4', existing_size_bytes: 3_000_000 } } })
        }
        return json(200, { restored: true, relative_path: 'clips/movie.avi' })
      }
      default:
        throw new Error(`Unhandled fetch in test: ${key}`)
    }
  }))
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('TrashDialog restore conflict', () => {
  it('shows both files and restores with the chosen resolution', async () => {
    const onRestored = vi.fn()
    render(<TrashDialog onClose={() => undefined} onRestored={onRestored} />)

    expect(await screen.findByText(/clips\/movie\.avi/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Восстановить|Restore$/ }))

    const compare = await screen.findByTestId('compare')
    expect(compare.textContent).toBe('trashed:/api/trash/t1/stream|existing:/api/files/f9/stream')
    expect(await screen.findByText(/1920×1080/)).toBeTruthy()
    await waitFor(() => expect(screen.getByText(/1280×720/)).toBeTruthy())

    fireEvent.click(screen.getByRole('button', { name: /заменить|replace/i }))
    await waitFor(() => expect(onRestored).toHaveBeenCalled())
    expect(restoreBodies).toEqual([null, { on_conflict: 'replace' }])
    await waitFor(() => expect(screen.queryByTestId('compare')).toBeNull())
  })
})
