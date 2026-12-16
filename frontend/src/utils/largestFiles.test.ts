import { describe, expect, it } from 'vitest'
import type { JobItem, JobSummary } from '../types/api'
import type { FileEntry } from '../types/api'
import {
  EMPTY_TRACKING,
  composeList,
  filesBeingConverted,
  hasBeenConverted,
  keepIds,
  updateTracking,
  type LargestFilesResponse,
  type LargestTracking,
} from './largestFiles'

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

function file(id: string, extra: Partial<FileEntry> = {}): FileEntry {
  return { id, file_name: `${id}.mp4`, converted_at: null, is_original: false, size_bytes: 100, ...extra } as FileEntry
}

function response(files: FileEntry[], kept: LargestFilesResponse['kept'] = []): LargestFilesResponse {
  return { total: files.length, total_size_bytes: 0, files, kept }
}

const NONE: ReadonlySet<string> = new Set()

describe('hasBeenConverted', () => {
  it('sees production mode (converted_at stamped) and test mode (renamed to an original)', () => {
    const before = { converted_at: null, is_original: false }
    expect(hasBeenConverted(before, file('a'))).toBe(false)
    expect(hasBeenConverted(before, file('a', { converted_at: '2026-01-01' }))).toBe(true)
    expect(hasBeenConverted(before, file('a', { is_original: true }))).toBe(true)
  })
})

describe('updateTracking', () => {
  it('watches a file once a job works on it, then pins it when the result shows', () => {
    let tracking: LargestTracking = updateTracking(EMPTY_TRACKING, response([file('a'), file('b')]), new Set(['a']))
    expect([...tracking.watch.keys()]).toEqual(['a'])
    expect(keepIds(tracking)).toEqual(['a'])

    // Still encoding: stays watched.
    tracking = updateTracking(tracking, response([file('a')], [{ head: 'a', files: [file('a')] }]), new Set(['a']))
    expect(tracking.pinned.size).toBe(0)

    // Done: the kept row shows converted_at, the job is no longer working on it.
    const done = file('a', { converted_at: 'now' })
    tracking = updateTracking(tracking, response([], [{ head: 'a', files: [done] }]), NONE)
    expect([...tracking.pinned]).toEqual(['a'])
    expect(tracking.watch.size).toBe(0)
  })

  it('forgets a file that finished without any change (skipped / failed) and one that was trashed', () => {
    const watching = updateTracking(EMPTY_TRACKING, response([file('a'), file('b')]), new Set(['a', 'b']))
    const next = updateTracking(watching, response([file('a')], [{ head: 'a', files: [file('a')] }]), NONE)
    expect(next.watch.size).toBe(0)
    expect(next.pinned.size).toBe(0)
  })

  it('does not give up on a file whose job was still running when the request went out', () => {
    const watching = updateTracking(EMPTY_TRACKING, response([file('a')]), new Set(['a']))
    // The unchanged row came back from a request sent while the job was still on it.
    const next = updateTracking(watching, response([file('a')], [{ head: 'a', files: [file('a')] }]), new Set(['a']))
    expect([...next.watch.keys()]).toEqual(['a'])
  })

  it('drops a pinned file that is gone', () => {
    const pinned: LargestTracking = { watch: new Map(), pinned: new Set(['a']) }
    expect(updateTracking(pinned, response([]), NONE).pinned.size).toBe(0)
  })
})

describe('composeList', () => {
  const originalFile = file('orig', { is_original: true, size_bytes: 900 })
  const converted = file('new', { converted_at: 'now', size_bytes: 90 })

  it('puts a pinned file back at its old slot though its new size dropped it from the top', () => {
    const fresh = response([file('x'), file('y'), file('z')], [{ head: 'a', files: [file('a', { converted_at: 'now' })] }])
    const { files, checkedIds } = composeList(['x', 'a', 'y'], fresh, new Set(['a']))
    expect(files.map((f) => f.id)).toEqual(['x', 'a', 'y', 'z'])
    expect([...checkedIds]).toEqual(['a'])
  })

  it('shows the preserved original and the converted file together; only the converted one is checked', () => {
    const fresh = response([file('x'), originalFile, file('y')], [{ head: 'orig', files: [originalFile, converted] }])
    const { files, checkedIds } = composeList(['x', 'orig', 'y'], fresh, new Set(['orig']))
    expect(files.map((f) => f.id)).toEqual(['x', 'orig', 'new', 'y'])
    expect([...checkedIds]).toEqual(['new'])
  })

  it('leaves unpinned watched files to the normal size order', () => {
    const fresh = response([file('a'), file('b')], [{ head: 'a', files: [file('a')] }])
    expect(composeList(['b', 'a'], fresh, new Set()).files.map((f) => f.id)).toEqual(['a', 'b'])
  })
})
