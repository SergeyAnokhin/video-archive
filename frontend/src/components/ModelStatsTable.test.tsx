// @vitest-environment jsdom
//
// Settings -> Tagging model comparison: one row per model from
// GET /api/settings/model-ratings, with the kept-share derived from the
// tag-level counts, or an empty hint before any run exists.
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import '../i18n'
import type { ModelStats } from '../types/api'
import { ModelStatsTable } from './ModelStatsTable'

function stats(overrides: Partial<ModelStats>): ModelStats {
  return {
    provider_type: 'openrouter', model_name: 'model-a', likes: 0, dislikes: 0, runs_total: 0,
    applied_count: 0, not_applied_count: 0, applied_unchanged_count: 0, applied_changed_count: 0,
    tags_kept: 0, tags_removed: 0, tags_added: 0,
    bench_files: 0, bench_f1: null, bench_precision: null, bench_recall: null,
    quality: {
      score: null, level: 'none', confidence: 0, attempts: 0, precision: null, recall: null, tags_kept: 0,
      tags_removed: 0, tags_added: 0, bench_files: 0, ignored_runs: 0, legacy_skipped: 0,
    },
    ...overrides,
  }
}

function mockRatings(ratings: ModelStats[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ ratings }) }) as Response),
  )
}

describe('ModelStatsTable', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('shows one row per model, busiest first, with the kept share', async () => {
    mockRatings([
      stats({ model_name: 'quiet', runs_total: 1, applied_unchanged_count: 1, tags_kept: 2 }),
      stats({ model_name: 'busy', runs_total: 4, applied_unchanged_count: 1, tags_kept: 6, tags_removed: 2, tags_added: 1 }),
    ])
    render(<ModelStatsTable />)

    await screen.findByText(/busy/)
    const rows = screen.getAllByRole('row').slice(1)
    expect(rows[0].textContent).toContain('busy')
    expect(rows[0].textContent).toContain('75%') // 6 kept of 8 suggested
    expect(rows[0].textContent).toContain('25%') // 1 of 4 runs applied as suggested
    expect(rows[1].textContent).toContain('quiet')
    expect(rows[1].textContent).toContain('100%')
  })

  it('shows how closely a model matched the hand-picked tags in tag tuning', async () => {
    mockRatings([
      stats({ model_name: 'tuned', bench_files: 3, bench_f1: 0.82 }),
      stats({ model_name: 'untuned', runs_total: 1 }),
    ])
    render(<ModelStatsTable />)

    await screen.findByText(/openrouter · tuned/i)
    const text = screen.getAllByRole('row').map((row) => row.textContent ?? '')
    expect(text.find((row) => row.includes('· untuned'))).not.toContain('🎯')
    expect(text.find((row) => row.includes('· tuned'))).toContain('🎯 82% (3)')
  })

  it('shows an empty hint when no model has been run', async () => {
    mockRatings([])
    render(<ModelStatsTable />)
    await screen.findByText(/no model runs yet|запусков моделей пока не было/i)
    expect(screen.queryByRole('table')).toBeNull()
  })
})
