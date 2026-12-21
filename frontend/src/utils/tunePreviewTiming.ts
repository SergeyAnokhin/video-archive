import { formatElapsedCompact, type DurationUnitLabels } from './format'

interface TimedItem {
  started_at: string | null
  finished_at: string | null
  message: string | null
}

/** Wall time one preview clip took (read, encode, validate, land on the source), seconds. */
export function clipEncodeSeconds(item: TimedItem | undefined): number | null {
  if (!item?.started_at || !item.finished_at) return null
  const seconds = (Date.parse(item.finished_at) - Date.parse(item.started_at)) / 1000
  return Number.isFinite(seconds) && seconds >= 0 ? seconds : null
}

/** Name of the remote worker that encoded the clip, or null when it was encoded on this backend.
 * Mirrors `clip_produced_on_worker` in backend/app/jobs/tune_preview.py. */
export function clipWorkerName(item: TimedItem | undefined): string | null {
  const match = /^Clip produced on worker '(.*)'\.$/.exec(item?.message ?? '')
  return match ? match[1] : null
}

/** Short clip time: a decimal under a minute ("4.2s"), so close profiles are told apart; "1m 5s" beyond. */
export function formatClipTime(seconds: number, units: DurationUnitLabels): string {
  return seconds < 60 ? `${seconds.toFixed(1)}${units.second}` : formatElapsedCompact(seconds, units)
}
