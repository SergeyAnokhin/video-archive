import { describe, expect, it } from 'vitest'
import type { JobItem, JobSummary } from '../types/api'
import { filesBeingConverted } from './largestFiles'

function job(id: string, status: JobSummary['status'], parameters: Record<string, unknown>, job_type = 'convert') {
  return { id, job_type, status, parameters } as JobSummary
}

function item(file_id: string, status: JobItem['status']): JobItem {
  return { file_id, status } as JobItem
}

describe('filesBeingConverted', () => {
  it('marks a single-file job running once it runs, queued before that', () => {
    expect(filesBeingConverted([job('j', 'queued', { file_id: 'a' })], {}).get('a')).toBe('queued')
    expect(filesBeingConverted([job('j', 'running', { file_id: 'a' })], {}).get('a')).toBe('running')
  })

  it('of a selection, only the item being encoded is running; finished files drop out', () => {
    const jobs = [job('j', 'running', { file_ids: ['a', 'b', 'c'] })]
    const items = { j: [item('a', 'completed'), item('b', 'running'), item('c', 'queued')] }
    expect([...filesBeingConverted(jobs, items)]).toEqual([
      ['b', 'running'],
      ['c', 'queued'],
    ])
  })

  it('learns the files of a folder job from its items alone', () => {
    const jobs = [job('j', 'running', { path: 'cam' })]
    const items = { j: [item('x', 'running'), item('y', 'queued'), item('z', 'skipped')] }
    expect(filesBeingConverted(jobs, items).get('x')).toBe('running')
    expect(filesBeingConverted(jobs, items).get('y')).toBe('queued')
    expect(filesBeingConverted(jobs, items).has('z')).toBe(false)
  })

  it('ignores finished jobs and other job types', () => {
    const jobs = [
      job('done', 'completed', { file_id: 'a' }),
      job('failed', 'failed', { file_id: 'b' }),
      job('prev', 'running', { file_id: 'c' }, 'preview'),
    ]
    expect(filesBeingConverted(jobs, {}).size).toBe(0)
  })

  it('shows the more active state when two jobs name the same file', () => {
    const jobs = [job('q', 'queued', { file_id: 'a' }), job('r', 'running', { file_id: 'a' })]
    expect(filesBeingConverted(jobs, {}).get('a')).toBe('running')
  })
})
