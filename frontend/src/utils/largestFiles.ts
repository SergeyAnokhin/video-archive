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

/** A file the screen asked to keep, followed by its original/converted partner (test-mode conversion keeps both). */
export interface KeptGroup {
  head: string
  files: FileEntry[]
}

export interface LargestFilesResponse {
  /** Files matching the kind filter, not just the listed top N. */
  total: number
  total_size_bytes: number
  files: FileEntry[]
  kept: KeptGroup[]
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

// --- Just-converted files stay on screen ------------------------------------
//
// While the screen is open, a file a convert job finishes is not dropped from
// the list (its new size would often push it out of the top N): it is "pinned"
// where it was, marked as converted, and -- in test mode, which keeps the
// original beside the new file -- shown together with that original, so the
// result can be checked on the spot. Closing the screen forgets all of it.

/** What a file looked like when a convert job was first seen working on it. */
export interface ConvertSnapshot {
  converted_at: string | null
  is_original: boolean
}

export interface LargestTracking {
  /** Files a job is working on (or was), waiting to show a change. */
  watch: ReadonlyMap<string, ConvertSnapshot>
  /** Files whose conversion went through: kept in the list until the screen closes. */
  pinned: ReadonlySet<string>
}

export const EMPTY_TRACKING: LargestTracking = { watch: new Map(), pinned: new Set() }

export function snapshotOf(file: FileEntry): ConvertSnapshot {
  return { converted_at: file.converted_at, is_original: file.is_original }
}

/**
 * Production mode rewrites the file (`converted_at` is stamped); test mode
 * renames it to `<name>.original.<ext>` and writes a new file beside it.
 */
export function hasBeenConverted(before: ConvertSnapshot, now: FileEntry): boolean {
  return now.converted_at !== before.converted_at || (now.is_original && !before.is_original)
}

/** Ids worth asking the backend to return whatever their size: pinned and still-watched files. */
export function keepIds(tracking: LargestTracking): string[] {
  return [...tracking.pinned, ...tracking.watch.keys()]
}

/**
 * Folds a fresh response into the tracking. `convertingAtIssue` are the files
 * a convert job was still working on when the request was *sent*: a watched
 * file that is not among them and shows no change was skipped or failed, while
 * one that changed is pinned. Files that vanished (trashed) are forgotten.
 */
export function updateTracking(
  tracking: LargestTracking,
  response: LargestFilesResponse,
  convertingAtIssue: ReadonlySet<string>,
): LargestTracking {
  const rows = new Map<string, FileEntry>(response.files.map((file) => [file.id, file]))
  for (const group of response.kept) {
    rows.set(group.head, group.files[0])
  }
  const keptHeads = new Set(response.kept.map((group) => group.head))

  const pinned = new Set([...tracking.pinned].filter((id) => keptHeads.has(id)))
  const watch = new Map<string, ConvertSnapshot>()
  for (const [id, before] of tracking.watch) {
    const row = rows.get(id)
    if (!row) {
      continue
    }
    if (hasBeenConverted(before, row)) {
      pinned.add(id)
    } else if (convertingAtIssue.has(id)) {
      watch.set(id, before)
    }
  }
  for (const id of convertingAtIssue) {
    const row = rows.get(id)
    if (row && !watch.has(id)) {
      watch.set(id, snapshotOf(row))
    }
  }
  return { watch, pinned }
}

/**
 * The list to draw: the fresh top N in size order, with every pinned file (and
 * its partner) put back at the slot its head had on screen before -- so a
 * converted file does not jump away from under the cursor.
 */
export function composeList(
  previousOrder: readonly string[],
  response: LargestFilesResponse,
  pinned: ReadonlySet<string>,
): { files: FileEntry[]; checkedIds: Set<string> } {
  const groups = response.kept.filter((group) => pinned.has(group.head))
  const pinnedIds = new Set(groups.flatMap((group) => group.files.map((file) => file.id)))
  const files = response.files.filter((file) => !pinnedIds.has(file.id))
  const slot = (group: KeptGroup) => {
    const previous = previousOrder.indexOf(group.head)
    return previous >= 0 ? previous : response.files.findIndex((file) => file.id === group.head)
  }
  const ordered = groups
    .map((group) => ({ group, at: slot(group) }))
    .sort((a, b) => (a.at < 0 ? Infinity : a.at) - (b.at < 0 ? Infinity : b.at))
  for (const { group, at } of ordered) {
    files.splice(at < 0 ? files.length : Math.min(at, files.length), 0, ...group.files)
  }
  const checkedIds = new Set(groups.flatMap((group) => group.files.filter((file) => !file.is_original).map((file) => file.id)))
  return { files, checkedIds }
}
