// Estimates how big a whole file would come out with a tuning variant's
// parameters, extrapolating from the short encoded fragment. A rough guess:
// it assumes the fragment is as complex as the rest of the video (video
// stream only -- the preview clips carry no audio).

/** Seconds of video the fragment really covers: the requested length, cut
 * short by the end of the source. */
export function fragmentSeconds(start: number, length: number, totalSeconds: number | null): number {
  if (totalSeconds === null || totalSeconds <= 0) return length
  return Math.max(0, Math.min(length, totalSeconds - start))
}

/** Estimated size of the full file, or `null` when it can't be derived. */
export function estimateFullSize(
  clipBytes: number | null, clipSeconds: number, totalSeconds: number | null,
): number | null {
  if (!clipBytes || clipSeconds <= 0 || totalSeconds === null || totalSeconds <= 0) return null
  return Math.round((clipBytes * totalSeconds) / clipSeconds)
}
