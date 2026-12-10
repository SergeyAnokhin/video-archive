// Keeps several <video> elements playing the same moment. The master defines
// the common timeline `t` (seconds into the compared fragment); each video
// has an `offset` (the original plays the full file, so its offset is the
// fragment's start, clips start at 0).

const HARD_DRIFT_SECONDS = 0.25
const SOFT_DRIFT_SECONDS = 0.03
const MAX_RATE_ADJUST = 0.1

export type SyncCorrection = { seekTo: number } | { rate: number }

/** What to do with a video whose clock is `videoTime` while the shared
 * timeline is at `t`: jump when far off, nudge `playbackRate` when slightly
 * off (a video running ahead slows down, one behind speeds up). */
export function computeSyncCorrection(t: number, videoTime: number, offset: number): SyncCorrection {
  const expected = t + offset
  const drift = videoTime - expected
  const abs = Math.abs(drift)
  if (abs > HARD_DRIFT_SECONDS) return { seekTo: Math.max(0, expected) }
  if (abs > SOFT_DRIFT_SECONDS) {
    const adjust = Math.max(-MAX_RATE_ADJUST, Math.min(MAX_RATE_ADJUST, drift * 0.5))
    return { rate: 1 - adjust }
  }
  return { rate: 1 }
}
