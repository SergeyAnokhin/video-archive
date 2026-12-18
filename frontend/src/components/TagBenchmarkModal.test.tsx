// @vitest-environment jsdom
//
// Tag tuning window: the file's own tags start as the reference, the cost is
// estimated before anything runs, every listed model is run with that
// reference, and the best match is listed first.
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { FileEntry } from '../types/api'
import { TagBenchmarkModal } from './TagBenchmarkModal'

const FILE = {
  id: 'f1', file_name: 'clip.mp4', extension: '.mp4', is_video_supported: true, is_image_supported: false,
} as FileEntry

function entry(id: string, model: string) {
  return {
    id, provider_type: 'openrouter', display_name: model, enabled: true, vision_model: model, text_model: null,
    batch_enabled: false, notes: null, sort_order: 0, has_api_key: true, key_suffix: null, created_at: '', updated_at: '',
  }
}

const TAGS = [
  { id: 't-beach', display_name: 'Beach', color: '#ff0000', description: 'Sand and sea', is_active: true },
  { id: 't-dog', display_name: 'Dog', color: '#00ff00', description: '', is_active: true },
]

function mockBackend(onRun: (body: { provider_entry_id: string; truth_tag_ids: string[] }) => unknown) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const json = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
    if (url.startsWith('/api/tags?')) return json({ tags: TAGS })
    if (url.endsWith('/tags')) return json({ tags: [{ tag_id: 't-beach', is_ai_vocabulary: true }] })
    if (url.endsWith('/provider-entries')) return json({ entries: [entry('e-slow', 'slow-model'), entry('e-best', 'best-model')] })
    if (url.endsWith('/model-pricing')) {
      return json({ prices: [{ provider_type: 'openrouter', model_name: 'best-model', input_per_million: 1, output_per_million: 4, source: 'manual' }] })
    }
    if (url.endsWith('/model-stars') ) return json({ stars: [] })
    if (url.endsWith('/model-ratings')) return json({ ratings: [] })
    if (url.endsWith('/tagging-settings')) return json({ request_timeout_seconds: 30 })
    if (url.endsWith('/tag-benchmark/estimate')) {
      return json({
        images: [{ data_url: 'data:image/jpeg;base64,AAAA', width: 320, height: 240 }],
        prompt: 'PROMPT TEXT: 0: Beach — Sand and sea',
        image_count: 1, prompt_chars: 400, tokens_in: 2000, tokens_out: 20,
      })
    }
    if (url.endsWith('/tag-benchmark/run')) {
      const out = onRun(JSON.parse(String(init?.body)))
      if (out instanceof Error) {
        return {
          ok: false, status: 400,
          json: async () => ({ detail: { error: { code: 'tag_lab_failed', message: out.message, raw_response: 'I cannot help with that', raw_full_response: { finish_reason: 'SAFETY' } } } }),
        } as Response
      }
      return json(out)
    }
    return json({})
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function result(model: string, f1: number) {
  return {
    provider_type: 'openrouter', model_name: model, threshold: 50, precision: f1, recall: f1, f1,
    matched: [{ tag_id: 't-beach', display_name: 'Beach', score: 90 }], extra: [], missed: [],
    tokens_in: 2000, tokens_out: 20, cost_usd: 0.001, duration_ms: 1234,
    raw_response: `[90, 0] from ${model}`, raw_full_response: { id: `api-${model}` },
  }
}

describe('TagBenchmarkModal', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('runs every model against the file tags and lists the best match first', async () => {
    const runs: string[][] = []
    mockBackend((body) => {
      runs.push(body.truth_tag_ids)
      return body.provider_entry_id === 'e-best' ? result('best-model', 0.9) : result('slow-model', 0.3)
    })
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)

    // The reference starts from the file's own AI tags, and the cost is shown before running.
    await screen.findAllByText(/≈ \$0\.0021/)
    const runButton = await screen.findByRole('button', { name: /(Прогнать модели|Run models) \(2\)/ })
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false))

    fireEvent.click(runButton)

    await waitFor(() => expect(screen.getAllByText(/90%|30%/).length).toBeGreaterThan(1))
    const order = screen.getAllByRole('listitem').map((item) => item.textContent ?? '')
    expect(order[0]).toContain('best-model')
    expect(order[1]).toContain('slow-model')
    expect(runs).toEqual([['t-beach'], ['t-beach']])
  })

  it('sorts the model list by a clicked column header, and resets on the third click', async () => {
    mockBackend(() => ({}))
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const names = () => screen.getAllByRole('listitem').map((item) => item.textContent ?? '')
    await waitFor(() => expect(names()).toHaveLength(2))
    expect(names()[0]).toContain('slow-model') // default order: the entries' own

    const header = screen.getByRole('button', { name: /^(Модель|Model)$/ })
    fireEvent.click(header) // A-Z
    expect(names()[0]).toContain('best-model')
    fireEvent.click(header) // Z-A
    expect(names()[0]).toContain('slow-model')
    fireEvent.click(screen.getByRole('button', { name: /^(Цена за 1M|Price per 1M)$/ })) // cheapest first, unpriced last
    expect(names()[0]).toContain('best-model')
    fireEvent.click(screen.getByRole('button', { name: /^(Цена за 1M|Price per 1M)/ }))
    fireEvent.click(screen.getByRole('button', { name: /^(Цена за 1M|Price per 1M)/ })) // third click: back to default
    expect(names()[0]).toContain('slow-model')
  })

  it('rates a model by stars right in the list and re-sorts at once', async () => {
    const saved: unknown[] = []
    const fetchMock = mockBackend(() => ({}))
    const base = fetchMock.getMockImplementation()!
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/model-stars') && init?.method === 'PUT') {
        const body = JSON.parse(String(init.body))
        saved.push(body)
        return { ok: true, status: 200, json: async () => ({ stars: [{ provider_type: body.provider_type, model_name: body.model_name, stars: body.stars }] }) } as Response
      }
      return base(url, init)
    })
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const names = () => screen.getAllByRole('listitem').map((item) => item.textContent ?? '')
    await waitFor(() => expect(names()).toHaveLength(2))
    expect(names()[0]).toContain('slow-model')

    // Four stars on the second (best-model) row: it jumps to the top.
    const bestRow = screen.getAllByRole('listitem')[1]
    fireEvent.click(within(bestRow).getAllByRole('radio')[4])
    await waitFor(() => expect(names()[0]).toContain('best-model'))
    expect(saved).toEqual([{ provider_type: 'openrouter', model_name: 'best-model', stars: 4 }])
  })

  it('cannot run until at least one correct tag is marked', async () => {
    mockBackend(() => result('x', 1))
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const runButton = await screen.findByRole('button', { name: /(Прогнать модели|Run models)/ })
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false))

    fireEvent.click(screen.getByRole('button', { name: 'Beach' })) // un-mark the only reference tag

    expect((runButton as HTMLButtonElement).disabled).toBe(true)
  })

  it('removes a model from the test by hand', async () => {
    mockBackend(() => result('x', 1))
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    await screen.findByText(/slow-model/)

    fireEvent.click(screen.getAllByRole('button', { name: /(Убрать модель|Remove this model)/ })[0])

    expect(screen.getAllByRole('listitem')).toHaveLength(1)
    expect(screen.getByRole('button', { name: /(Прогнать модели|Run models) \(1\)/ })).toBeTruthy()
  })

  it('shows what was sent: the images and the prompt', async () => {
    mockBackend(() => result('x', 1))
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)

    fireEvent.click(await screen.findByRole('button', { name: /(Показать промпт|Show prompt)/ }))

    expect(screen.getByText(/PROMPT TEXT: 0: Beach — Sand and sea/)).toBeTruthy()
  })

  it('asks every model at once, so all requests are out before any answer is back', async () => {
    const pending: Array<() => void> = []
    const fetchMock = mockBackend(() => result('x', 1))
    const base = fetchMock.getMockImplementation() as (url: string, init?: RequestInit) => Promise<Response>
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/tag-benchmark/run')) await new Promise<void>((resolve) => pending.push(resolve))
      return base(url, init)
    })
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const runButton = await screen.findByRole('button', { name: /(Прогнать модели|Run models) \(2\)/ })
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false))

    fireEvent.click(runButton)

    await waitFor(() => expect(pending).toHaveLength(2))
    pending.forEach((resolve) => resolve())
    await waitFor(() => expect(screen.getAllByText(/100%/).length).toBeGreaterThan(0))
  })

  it('keeps the reason a model failed, lets you read what came back, and retry only that model', async () => {
    let bestCalls = 0
    let slowCalls = 0
    mockBackend((body) => {
      if (body.provider_entry_id === 'e-slow') {
        slowCalls += 1
        return new Error('Blocked by the safety filter')
      }
      bestCalls += 1
      return result('best-model', 0.9)
    })
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const runButton = await screen.findByRole('button', { name: /(Прогнать модели|Run models)/ })
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(runButton)

    await screen.findAllByText(/Blocked by the safety filter/)
    const slowRow = () => screen.getAllByRole('listitem').find((item) => item.textContent?.includes('slow-model')) as HTMLElement
    fireEvent.click(within(slowRow()).getByRole('button', { name: /(Что ответила модель и API|What the model and the API replied)/ }))

    expect(screen.getByRole('alert').textContent).toContain('Blocked by the safety filter')
    expect(screen.getByText('I cannot help with that')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /(Ответ API|API reply)/ }))
    expect(screen.getByText(/"finish_reason": "SAFETY"/)).toBeTruthy()
    fireEvent.keyDown(document, { code: 'Escape' })

    fireEvent.click(within(slowRow()).getByRole('button', { name: /(Запросить эту модель ещё раз|Ask this model again)/ }))
    await waitFor(() => expect(slowCalls).toBe(2))
    expect(bestCalls).toBe(1) // the healthy model was not asked again
  })

  it('retries only the failed models, and runs only the ones not asked yet, keeping the other results', async () => {
    const calls: Record<string, number> = { 'e-slow': 0, 'e-best': 0 }
    mockBackend((body) => {
      calls[body.provider_entry_id] += 1
      if (body.provider_entry_id === 'e-slow') return new Error('Blocked by the safety filter')
      return result('best-model', 0.9)
    })
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const runButton = await screen.findByRole('button', { name: /(Прогнать модели|Run models)/ })
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false))
    // Run with only the best model: the slow one is taken out by hand.
    fireEvent.click(screen.getAllByRole('button', { name: /(Убрать модель|Remove this model)/ })[0])
    fireEvent.click(await screen.findByRole('button', { name: /(Прогнать модели|Run models) \(1\)/ }))
    await waitFor(() => expect(calls).toEqual({ 'e-slow': 0, 'e-best': 1 }))
    await screen.findAllByText(/90%/)

    // The slow model comes back into the list: only it is run, the best one stays.
    fireEvent.click(screen.getByRole('button', { name: /(Вернуть|Restore)/ }))
    fireEvent.click(await screen.findByRole('button', { name: /(Прогнать остальные|Run the rest) \(1\)/ }))
    await waitFor(() => expect(calls).toEqual({ 'e-slow': 1, 'e-best': 1 }))
    await screen.findAllByText(/Blocked by the safety filter/)

    // It failed: the retry-failed button asks it again and nobody else.
    fireEvent.click(screen.getByRole('button', { name: /(Повторить с ошибками|Retry failed) \(1\)/ }))
    await waitFor(() => expect(calls).toEqual({ 'e-slow': 2, 'e-best': 1 }))
    expect(screen.queryByRole('button', { name: /(Прогнать остальные|Run the rest)/ })).toBeNull()
  })

  it('shows the model reply and the full API reply of a finished model', async () => {
    mockBackend((body) => result(body.provider_entry_id === 'e-best' ? 'best-model' : 'slow-model', 0.9))
    render(<TagBenchmarkModal file={FILE} onClose={() => {}} />)
    const runButton = await screen.findByRole('button', { name: /(Прогнать модели|Run models)/ })
    await waitFor(() => expect((runButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(runButton)

    const buttons = await screen.findAllByRole('button', { name: /(Что ответила модель и API|What the model and the API replied)/ })
    fireEvent.click(buttons[0])

    expect(screen.getByText(/\[90, 0\] from (best|slow)-model/)).toBeTruthy()
    expect(screen.getByText(/1\.2 s/)).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /(Ответ API|API reply)/ }))
    expect(screen.getByText(/"id": "api-(best|slow)-model"/)).toBeTruthy()
  })
})
