import { describe, expect, it } from 'vitest'
import type { JobItem, JobSummary } from '../types/api'
import {
  MAX_LOADED,
  PAGE_SIZE,
  convertActivitySignature,
  convertibleIds,
  reloadLimit,
  sizeShare,
  type LargestFile,
} from './largestFiles'

function job(id: string, status: JobSummary['status'], job_type = 'convert'): JobSummary {
  return { id, job_type, status } as JobSummary
}

function item(status: JobItem['status']): JobItem {
  return { status } as JobItem
}

describe('convertActivitySignature', () => {
  it('changes when a convert job starts, finishes a file, and ends', () => {
    const seen = [
      convertActivitySignature([], {}),
      convertActivitySignature([job('j1', 'queued')], {}),
      convertActivitySignature([job('j1', 'running')], { j1: [item('running'), item('queued')] }),
      convertActivitySignature([job('j1', 'running')], { j1: [item('completed'), item('running')] }),
      // Items are only fetched while a job runs: the end shows up as the status change.
      convertActivitySignature([job('j1', 'completed')], {}),
    ]
    expect(new Set(seen).size).toBe(seen.length)
  })

  it('is stable while nothing happens, whatever the job order', () => {
    const jobs = [job('a', 'completed'), job('b', 'completed')]
    expect(convertActivitySignature(jobs, {})).toBe(convertActivitySignature([...jobs].reverse(), {}))
  })

  it('ignores jobs that cannot change a file size', () => {
    expect(convertActivitySignature([job('p', 'running', 'preview'), job('t', 'queued', 'tag')], {})).toBe('')
  })
})

describe('reloadLimit', () => {
  it('keeps the already loaded extent, within bounds', () => {
    expect(reloadLimit(0)).toBe(PAGE_SIZE)
    expect(reloadLimit(300)).toBe(300)
    expect(reloadLimit(MAX_LOADED + 10)).toBe(MAX_LOADED)
  })
})

describe('convertibleIds', () => {
  it('keeps only selected videos', () => {
    const files = [
      { id: '1', is_video_supported: true },
      { id: '2', is_video_supported: false },
      { id: '3', is_video_supported: true },
    ] as LargestFile[]
    expect(convertibleIds(files, new Set(['1', '2']))).toEqual(['1'])
  })
})

describe('sizeShare', () => {
  it('scales to the biggest file and never collapses to zero for a real file', () => {
    expect(sizeShare(500, 1000)).toBe(50)
    expect(sizeShare(1, 1_000_000)).toBe(1)
    expect(sizeShare(0, 1000)).toBe(0)
    expect(sizeShare(5, 0)).toBe(0)
  })
})
