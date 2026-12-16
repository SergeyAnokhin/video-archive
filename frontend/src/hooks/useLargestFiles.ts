import { useEffect, useRef, useState } from 'react'
import { api } from '../api/client'
import type { FileEntry } from '../types/api'
import {
  EMPTY_TRACKING,
  composeList,
  keepIds,
  updateTracking,
  type ConvertState,
  type LargestFilesResponse,
  type LargestMode,
  type LargestTracking,
} from '../utils/largestFiles'

const MAX_KEEP = 150

export interface LargestList {
  files: FileEntry[]
  /** Converted results to check (the preserved originals carry their own marker). */
  checkedIds: ReadonlySet<string>
  /** Whole filtered set, not just the listed files. */
  totals: { count: number; sizeBytes: number }
}

/**
 * The largest-files list for the library grid. Reloads when the filters, the
 * library's reload tick, or the set of files a convert job is working on
 * change -- and keeps files whose conversion just finished on screen (see
 * `utils/largestFiles.ts`) until `mode` goes back to null.
 */
export function useLargestFiles(
  mode: LargestMode | null,
  reloadTick: number,
  converting: ReadonlyMap<string, ConvertState>,
): { list: LargestList | null; failed: boolean } {
  const [list, setList] = useState<LargestList | null>(null)
  const [failed, setFailed] = useState(false)
  const tracking = useRef<LargestTracking>(EMPTY_TRACKING)
  const order = useRef<string[]>([])
  const convertingRef = useRef(converting)
  convertingRef.current = converting
  const requestRef = useRef(0)
  const active = mode !== null
  const convertingKey = [...converting].map(([id, state]) => `${id}:${state}`).sort().join(',')

  useEffect(() => {
    if (!active) {
      requestRef.current += 1
      tracking.current = EMPTY_TRACKING
      order.current = []
      setList(null)
      setFailed(false)
    }
  }, [active])

  useEffect(() => {
    if (!mode) {
      return
    }
    const request = ++requestRef.current
    const convertingAtIssue = new Set(convertingRef.current.keys())
    const params = new URLSearchParams({ kind: mode.kind, limit: String(mode.limit) })
    const keep = keepIds(tracking.current).slice(-MAX_KEEP)
    if (keep.length > 0) {
      params.set('keep', keep.join(','))
    }
    api<LargestFilesResponse>(`/api/largest-files?${params.toString()}`)
      .then((response) => {
        if (request !== requestRef.current) {
          return
        }
        tracking.current = updateTracking(tracking.current, response, convertingAtIssue)
        const composed = composeList(order.current, response, tracking.current.pinned)
        order.current = composed.files.map((file) => file.id)
        setList({
          files: composed.files,
          checkedIds: composed.checkedIds,
          totals: { count: response.total, sizeBytes: response.total_size_bytes },
        })
        setFailed(false)
      })
      .catch(() => {
        if (request === requestRef.current) {
          setFailed(true)
        }
      })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode?.kind, mode?.limit, reloadTick, convertingKey, active])

  return { list, failed }
}
