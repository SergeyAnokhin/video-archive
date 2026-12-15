// @vitest-environment jsdom
//
// Photo Tune window (ImageTuneModal): Generate posts the variant rows (empty
// max side = keep the size, quality clamped to 1-100), every result becomes a
// tile next to the original, and the ticked variant's parameters are what
// "Apply to file" and "Save as profile" send.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { FileEntry } from '../types/api'
import { ImageTuneModal } from './ImageTuneModal'

const FILE = { id: 'f1', file_name: 'shot.png', size_bytes: 5_000_000 } as FileEntry

function jsonResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as Response
}

function mockBackend() {
  const bodies: Record<string, unknown> = {}
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString()
    const key = `${init?.method ?? 'GET'} ${url.split('?')[0]}`
    if (typeof init?.body === 'string') bodies[key] = JSON.parse(init.body)
    switch (key) {
      case 'GET /api/image-profiles':
        return jsonResponse({ profiles: [] })
      case 'POST /api/image-tune/run':
        return jsonResponse({
          session_id: 's1',
          original: { width: 4000, height: 3000 },
          variants: [
            { index: 0, max_dimension: 1920, quality: 85, progressive: true, width: 1920, height: 1440, size_bytes: 500_000 },
            { index: 1, max_dimension: 1920, quality: 75, progressive: true, width: 1920, height: 1440, size_bytes: 300_000 },
          ],
        })
      case 'POST /api/image-tune/apply':
        return jsonResponse({
          relative_path: 'shot.jpg', file_name: 'shot.jpg', size_bytes: 300_000,
          source_size_bytes: 5_000_000, width: 1920, height: 1440,
        })
      case 'POST /api/image-profiles':
        return jsonResponse({ id: 'p1' })
      case 'DELETE /api/image-tune/s1':
        return jsonResponse({ deleted: true })
      default:
        throw new Error(`Unhandled fetch in test: ${key}`)
    }
  })
  vi.stubGlobal('fetch', fetchMock)
  return bodies
}

describe('ImageTuneModal', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} unobserve() {} })
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('generates the rows, applies and saves the ticked variant\'s parameters', async () => {
    const bodies = mockBackend()
    const onApplied = vi.fn()
    vi.stubGlobal('confirm', () => true)
    render(<ImageTuneModal file={FILE} onClose={() => undefined} onApplied={onApplied} />)

    fireEvent.click(screen.getByRole('button', { name: /generate|сгенерировать/i }))
    await screen.findByText(/4000×3000/)

    expect(bodies['POST /api/image-tune/run']).toEqual({
      file_id: 'f1',
      session_id: null,
      variants: [
        { max_dimension: 1920, quality: 85, progressive: true },
        { max_dimension: 1920, quality: 75, progressive: true },
        { max_dimension: 1280, quality: 75, progressive: true },
      ],
    })
    // Delta against the original's real size is shown on each variant.
    expect(screen.getByText(/1920×1440 · 293\.0 KB \(−94%\)/)).toBeTruthy()

    // Nothing to apply until a variant is ticked.
    expect(screen.queryByRole('button', { name: /apply to file|применить к файлу/i })).toBeNull()
    fireEvent.click(screen.getAllByRole('button', { name: /choose this variant|выбрать этот вариант/i })[1])

    fireEvent.change(screen.getByPlaceholderText(/profile name|название профиля/i), { target: { value: 'Web' } })
    fireEvent.click(screen.getByRole('button', { name: /save as profile|сохранить как профиль/i }))
    await waitFor(() => expect(bodies['POST /api/image-profiles']).toBeDefined())
    expect(bodies['POST /api/image-profiles']).toEqual({
      name: 'Web', max_dimension: 1920, quality: 75, progressive: true,
    })

    fireEvent.click(screen.getByRole('button', { name: /apply to file|применить к файлу/i }))
    await waitFor(() => expect(onApplied).toHaveBeenCalled())
    expect(bodies['POST /api/image-tune/apply']).toEqual({
      file_id: 'f1', max_dimension: 1920, quality: 75, progressive: true,
    })
    // The header follows the replaced file.
    expect(screen.getByText(/shot\.jpg · 293\.0 KB/)).toBeTruthy()
  })

  it('sends an empty max side as "keep the size" and clamps quality', async () => {
    const bodies = mockBackend()
    render(<ImageTuneModal file={FILE} onClose={() => undefined} onApplied={() => undefined} />)

    const [dimension] = screen.getAllByPlaceholderText(/original|оригинал/i)
    fireEvent.change(dimension, { target: { value: '' } })
    fireEvent.change(screen.getAllByRole('spinbutton')[1], { target: { value: '250' } })
    fireEvent.click(screen.getByRole('button', { name: /generate|сгенерировать/i }))
    await screen.findByText(/4000×3000/)

    const variants = (bodies['POST /api/image-tune/run'] as { variants: unknown[] }).variants
    expect(variants[0]).toEqual({ max_dimension: null, quality: 100, progressive: true })
  })
})
