// "Largest files": the library grid showing the top N videos/photos of the
// source by size (`GET /api/largest-files`), plus the logic that marks the
// files a convert job is working on right now.

import type { FileEntry, JobItem, JobSummary } from '../types/api'

export type LargestKind = 'all' | 'video' | 'image'

export interface LargestMode {
  kind: LargestKind
  limit: number
}

export const LARGEST_KINDS: LargestKind[] = ['all', 'video', 'image']
export const LARGEST_LIMITS = [10, 50, 100, 200]
export const DEFAULT_LARGEST: LargestMode = { kind: 'all', limit: 50 }

export interface LargestFilesResponse {
  /** Files matching the kind filter, not just the listed top N. */
  total: number
  total_size_bytes: number
  files: FileEntry[]
}

export type ConvertState = 'running' | 'queued'

const FINISHED_ITEM = new Set(['completed', 'failed', 'cancelled', 'skipped'])

function stringIds(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : []
}

/**
 * Files an unfinished convert job still has to process: `running` for the one
 * being encoded now, `queued` for the rest. A job names its files in its
 * parameters (single file / selection) or only through its items (a folder
 * job); finished items drop out, so a tile's marker disappears as soon as its
 * own file is done, before the whole job ends.
 */
export function filesBeingConverted(
  jobs: JobSummary[],
  jobItemsById: Record<string, JobItem[]>,
): Map<string, ConvertState> {
  const states = new Map<string, ConvertState>()
  for (const job of jobs) {
    if (job.job_type !== 'convert' || !['queued', 'running', 'paused'].includes(job.status)) {
      continue
    }
    const items = jobItemsById[job.id] ?? []
    const finished = new Set(items.filter((item) => FINISHED_ITEM.has(item.status) && item.file_id).map((i) => i.file_id))
    const running = new Set(items.filter((item) => item.status === 'running' && item.file_id).map((i) => i.file_id))
    const named = [
      ...stringIds([job.parameters.file_id]),
      ...stringIds(job.parameters.file_ids),
      ...items.filter((item) => !FINISHED_ITEM.has(item.status) && item.file_id).map((item) => item.file_id as string),
    ]
    const alone = items.length === 0 && named.length === 1
    for (const id of named) {
      if (finished.has(id)) {
        continue
      }
      const state: ConvertState = running.has(id) || (alone && job.status === 'running') ? 'running' : 'queued'
      // A file named by two jobs shows the more active state.
      if (state === 'running' || !states.has(id)) {
        states.set(id, state)
      }
    }
  }
  return states
}
