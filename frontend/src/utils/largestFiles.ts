// Data shape of `GET /api/largest-files` and the pure logic behind the
// "Largest files" screen (keeping its list current while conversions run).

import type { FileEntry, JobItem, JobSummary } from '../types/api'

export type LargestKind = 'all' | 'video' | 'image'

export interface LargestFile extends FileEntry {
  relative_path: string
  width: number | null
  height: number | null
  video_codec: string | null
}

export interface LargestFilesResponse {
  /** Files matching the filter, not just the returned page. */
  total: number
  total_size_bytes: number
  files: LargestFile[]
}

export const PAGE_SIZE = 100
/** Server-side ceiling of one request (`le=5000` in routers/largest_files.py). */
export const MAX_LOADED = 5000

/**
 * How many rows a reload asks for, so the list does not shrink back to the
 * first page after the user paged further: at least what is shown now.
 */
export function reloadLimit(loadedCount: number): number {
  return Math.min(MAX_LOADED, Math.max(PAGE_SIZE, loadedCount))
}

const DONE_ITEM_STATUSES = new Set(['completed', 'failed', 'cancelled', 'skipped'])

/**
 * A string that changes whenever a convert job appears, changes status or
 * finishes one more file -- the moments at which some file's size on disk may
 * have changed. The screen reloads its list when it differs from the previous
 * render's value. `jobItemsById` only holds items of running/paused jobs, so
 * the final change is the job's own status turning terminal.
 */
export function convertActivitySignature(jobs: JobSummary[], jobItemsById: Record<string, JobItem[]>): string {
  return jobs
    .filter((job) => job.job_type === 'convert')
    .map((job) => {
      const finished = (jobItemsById[job.id] ?? []).filter((item) => DONE_ITEM_STATUSES.has(item.status)).length
      return `${job.id}:${job.status}:${finished}`
    })
    .sort()
    .join('|')
}

/** Ids of the selected files that a video conversion job can take. */
export function convertibleIds(files: LargestFile[], selectedIds: ReadonlySet<string>): string[] {
  return files.filter((file) => selectedIds.has(file.id) && file.is_video_supported).map((file) => file.id)
}

/** Bar width (0-100) of a file's size relative to the biggest one listed. */
export function sizeShare(sizeBytes: number, maxBytes: number): number {
  if (maxBytes <= 0 || sizeBytes <= 0) {
    return 0
  }
  return Math.min(100, Math.max(1, Math.round((sizeBytes / maxBytes) * 100)))
}
