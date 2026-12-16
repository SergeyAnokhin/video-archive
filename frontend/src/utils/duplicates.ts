// Data shapes of `GET /api/duplicates`, the "which copy to keep" rules and the
// "what to do on open" decision of the Duplicates screen.

import type { JobStatus, JobSummary } from '../types/api'
import { dirname } from './format'

export interface DuplicateSide {
  id: string
  relative_path: string
  file_name: string
  kind: 'video' | 'image'
  is_video_supported: boolean
  is_image_supported: boolean
  size_bytes: number | null
  width: number | null
  height: number | null
  duration_seconds: number | null
  has_preview_asset: boolean
  preview_generated_at: string | null
  /** The file sits in a starred folder (or below one). */
  in_favorite: boolean
}

export interface DuplicatePair {
  /** 0-100; exact copies are always 100. */
  similarity: number
  exact: boolean
  a: DuplicateSide
  b: DuplicateSide
}

export interface DuplicateRun {
  job_id: string
  scope_path: string
  kinds: string[]
  compared_files: number
  skipped_without_signature: number
  finished_at: string
}

export interface DuplicatesResponse {
  run: DuplicateRun | null
  pairs: DuplicatePair[]
}

export type Side = 'a' | 'b'

/** What the screen does when it opens, given the stored result and the jobs list. */
export type OpenAction =
  | { kind: 'show' }
  | { kind: 'attach'; job: JobSummary } // a search is queued / running / paused: follow it
  | { kind: 'interrupted'; job: JobSummary } // the last search failed or was cancelled: offer to continue
  | { kind: 'start' } // nothing was ever searched: start one for the whole source

const ACTIVE_STATUSES: JobStatus[] = ['queued', 'running', 'paused']

export function isActiveSearch(job: JobSummary): boolean {
  return ACTIVE_STATUSES.includes(job.status)
}

export function latestDuplicatesJob(jobs: JobSummary[]): JobSummary | null {
  const found = jobs.filter((job) => job.job_type === 'duplicates')
  found.sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
  return found[0] ?? null
}

export function decideOnOpen(run: DuplicateRun | null, jobs: JobSummary[]): OpenAction {
  const latest = latestDuplicatesJob(jobs)
  if (latest && isActiveSearch(latest)) {
    return { kind: 'attach', job: latest }
  }
  // A failed attempt older than the stored result no longer matters.
  if (
    latest &&
    (latest.status === 'failed' || latest.status === 'cancelled') &&
    (!run || Date.parse(latest.created_at) > Date.parse(run.finished_at))
  ) {
    return { kind: 'interrupted', job: latest }
  }
  return run ? { kind: 'show' } : { kind: 'start' }
}

export function pixelCount(side: DuplicateSide): number | null {
  return side.width && side.height ? side.width * side.height : null
}

/** The side that is strictly larger by `value`, or null when equal / unknown. */
function larger(a: number | null, b: number | null): Side | null {
  if (a === null || b === null || a === b) {
    return null
  }
  return a > b ? 'a' : 'b'
}

export function biggerSize(pair: Pick<DuplicatePair, 'a' | 'b'>): Side | null {
  return larger(pair.a.size_bytes, pair.b.size_bytes)
}

export function biggerResolution(pair: Pick<DuplicatePair, 'a' | 'b'>): Side | null {
  return larger(pixelCount(pair.a), pixelCount(pair.b))
}

/**
 * Which copy to keep: the one in a starred folder (already sorted out), else
 * the one with more pixels, else the bigger file. Null when nothing tells
 * them apart -- the user decides.
 */
export function recommendKeep(pair: Pick<DuplicatePair, 'a' | 'b'>): Side | null {
  if (pair.a.in_favorite !== pair.b.in_favorite) {
    return pair.a.in_favorite ? 'a' : 'b'
  }
  return biggerResolution(pair) ?? biggerSize(pair)
}

/** The same pair with the recommended copy on the left (`a`). */
export function orderPair(pair: DuplicatePair): DuplicatePair {
  return recommendKeep(pair) === 'b' ? { ...pair, a: pair.b, b: pair.a } : pair
}

function pairSize(pair: Pick<DuplicatePair, 'a' | 'b'>): number {
  return Math.max(pair.a.size_bytes ?? 0, pair.b.size_bytes ?? 0)
}

/** Pairs at or above the similarity threshold, each ordered keep-left, the
 * biggest files first (the most space to win back), then the most alike. */
export function visiblePairs(pairs: DuplicatePair[], minSimilarity: number): DuplicatePair[] {
  return pairs
    .filter((pair) => pair.similarity >= minSimilarity)
    .map(orderPair)
    .sort((x, y) => pairSize(y) - pairSize(x) || y.similarity - x.similarity)
}

/** Which of the shown values differ between the two files; the rest are shown muted. */
export interface PairDiff {
  name: boolean
  folder: boolean
  size: boolean
  resolution: boolean
  duration: boolean
}

export function pairDiff(pair: Pick<DuplicatePair, 'a' | 'b'>): PairDiff {
  const { a, b } = pair
  return {
    name: a.file_name !== b.file_name,
    folder: dirname(a.relative_path) !== dirname(b.relative_path),
    size: a.size_bytes !== b.size_bytes,
    resolution: pixelCount(a) !== pixelCount(b) || a.width !== b.width,
    duration: Math.round(a.duration_seconds ?? -1) !== Math.round(b.duration_seconds ?? -1),
  }
}

/** Drops every pair that involves one of `fileIds` (they were just trashed). */
export function withoutFiles(pairs: DuplicatePair[], fileIds: string[]): DuplicatePair[] {
  const gone = new Set(fileIds)
  return pairs.filter((pair) => !gone.has(pair.a.id) && !gone.has(pair.b.id))
}

export function pairKey(pair: Pick<DuplicatePair, 'a' | 'b'>): string {
  return [pair.a.id, pair.b.id].sort().join(':')
}
